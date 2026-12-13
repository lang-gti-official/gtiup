#if defined(__linux__) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

/* POSIX/libarchive mechanisms for the GTI policy in lib.gti. */
#include "vendor/libarchive/archive.h"
#include "vendor/libarchive/archive_entry.h"
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

/* st_blocks uses 512-byte units on macOS and Linux. Leave shared files
   out of the estimate because other links may survive collection. */
int64_t manager_allocated_bytes(const char *path) {
  struct stat info;
  if (lstat(path, &info) || info.st_blocks < 0 || info.st_blocks > INT64_MAX / 512) return -1;
  if (!S_ISDIR(info.st_mode) && info.st_nlink > 1) return 0;
  return (int64_t)info.st_blocks * 512;
}

struct manager_reader { struct archive *archive; struct archive_entry *entry; int fd; };
void manager_archive_close(int64_t handle) {
  struct manager_reader *r = (struct manager_reader *)(intptr_t)handle;
  if (!r) return;
  archive_read_free(r->archive); close(r->fd); free(r);
}
int64_t manager_archive_open(const char *path) {
  struct manager_reader *r = calloc(1, sizeof(*r));
  if (!r) return 0;
  r->fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
  struct stat info;
  if (r->fd < 0 || fstat(r->fd, &info) || !S_ISREG(info.st_mode)) {
    if (r->fd >= 0) close(r->fd);
    free(r); return 0;
  }
  r->archive = archive_read_new();
  if (!r->archive) { close(r->fd); free(r); return 0; }
  if (archive_read_support_filter_gzip(r->archive) != ARCHIVE_OK ||
      archive_read_support_format_tar(r->archive) != ARCHIVE_OK ||
      archive_read_open_fd(r->archive, r->fd, 65536) != ARCHIVE_OK) {
    manager_archive_close((int64_t)(intptr_t)r); return 0;
  }
  return (int64_t)(intptr_t)r;
}
int manager_archive_next(int64_t handle) {
  struct manager_reader *r = (struct manager_reader *)(intptr_t)handle;
  int code = archive_read_next_header(r->archive, &r->entry);
  return code == ARCHIVE_EOF ? 0 : code == ARCHIVE_OK ? 1 : -1;
}
const char *manager_archive_name(int64_t handle) {
  struct manager_reader *r = (struct manager_reader *)(intptr_t)handle;
  const char *s = archive_entry_pathname(r->entry);
  return s && strnlen(s, 4097) <= 4096 ? s : NULL;
}
const char *manager_archive_link(int64_t handle) {
  struct manager_reader *r = (struct manager_reader *)(intptr_t)handle;
  const char *s = archive_entry_symlink(r->entry);
  return s && strnlen(s, 4097) <= 4096 ? s : NULL;
}
int manager_archive_kind(int64_t handle) {
  struct manager_reader *r = (struct manager_reader *)(intptr_t)handle;
  if (archive_entry_hardlink(r->entry) || archive_entry_is_encrypted(r->entry)) return 0;
  mode_t type = archive_entry_filetype(r->entry);
  return type == AE_IFREG ? 1 : type == AE_IFDIR ? 2 : type == AE_IFLNK ? 3 : 0;
}
int64_t manager_archive_size(int64_t handle) {
  struct manager_reader *r = (struct manager_reader *)(intptr_t)handle;
  return archive_entry_size(r->entry);
}
int manager_archive_write(int64_t handle, const char *target) {
  struct manager_reader *r = (struct manager_reader *)(intptr_t)handle;
  if (manager_archive_kind(handle) != 1 || archive_entry_size(r->entry) < 0) return -1;
  int fd = open(target, O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC | O_NOFOLLOW, 0600);
  if (fd < 0) return -1;
  uint64_t remaining = (uint64_t)archive_entry_size(r->entry);
  unsigned char bytes[65536];
  int result = -1;
  for (;;) {
    la_ssize_t count = archive_read_data(r->archive, bytes, sizeof(bytes));
    if (count < 0 || (uint64_t)count > remaining) break;
    if (!count) {
      if (!remaining && fchmod(fd, archive_entry_perm(r->entry) & 0777) == 0) result = 0;
      break;
    }
    remaining -= (uint64_t)count;
    la_ssize_t offset = 0;
    while (offset < count) {
      ssize_t n = write(fd, bytes + offset, (size_t)(count - offset));
      if (n < 0 && errno == EINTR) continue;
      if (n <= 0) goto done;
      offset += n;
    }
  }
done:
  if (close(fd)) result = -1;
  if (result) unlink(target);
  return result;
}
static int64_t monotonic_ms(void) {
  struct timespec now;
  if (clock_gettime(CLOCK_MONOTONIC, &now)) return -1;
  return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}
/* Source builds can run for minutes and emit arbitrary amounts of text.
   Drain both streams continuously and retain just the last 4 KiB on failure.
   Only the child gets redirected. The manager's own diagnostics stay live. */
static int wait_stage(pid_t pid, int fd, const char *stage) {
  char tail[4096];
  size_t used = 0;
  int status = 0, reaped = 0, failed = 0;
  int live = isatty(STDERR_FILENO);
  int64_t start = monotonic_ms(), seconds = 0;
  fprintf(stderr, "gtiup: %s...%s", stage, live ? " 0s" : "");
  fflush(stderr);
  while (!reaped || fd >= 0) {
    int64_t now = monotonic_ms();
    if (start >= 0 && now >= start && (now - start) / 1000 != seconds) {
      seconds = (now - start) / 1000;
      if (live) fprintf(stderr, "\rgtiup: %s... %llds", stage, (long long)seconds);
    }
    struct pollfd input = {fd, POLLIN, 0};
    int ready = poll(&input, 1, reaped ? 0 : 200);
    if (ready < 0 && errno == EINTR) continue;
    if (ready < 0 || (input.revents & (POLLERR | POLLNVAL))) { failed = 1; break; }
    if (ready > 0) {
      char chunk[sizeof tail];
      ssize_t n = read(fd, chunk, sizeof chunk);
      if (n < 0 && errno == EINTR) continue;
      if (n < 0) { failed = 1; break; }
      if (!n) {
        close(fd);
        fd = -1;
      } else {
        size_t keep = sizeof tail - (size_t)n;
        if (used > keep) {
          memmove(tail, tail + used - keep, keep);
          used = keep;
        }
        memcpy(tail + used, chunk, (size_t)n);
        used += (size_t)n;
      }
    } else if (reaped) break; /* A background process may still own the pipe. */
    if (!reaped) {
      pid_t done = waitpid(pid, &status, WNOHANG);
      if (done < 0 && errno != EINTR) { failed = 1; break; }
      reaped = done == pid;
    }
  }
  if (fd >= 0) close(fd);
  if (!reaped) {
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
  }
  int64_t end = monotonic_ms();
  if (start >= 0 && end >= start) seconds = (end - start) / 1000;
  failed = failed || !WIFEXITED(status) || WEXITSTATUS(status) != 0;
  if (live) fprintf(stderr, "\rgtiup: %s...", stage);
  fprintf(stderr, " %llds%s\n", (long long)seconds, failed ? " (failed)" : "");
  if (failed && used) {
    fwrite(tail, 1, used, stderr);
    if (tail[used - 1] != '\n') fputc('\n', stderr);
  }
  return failed;
}

extern char **environ;
int manager_run_stage(const char *stage, const uint8_t *words, size_t size, int verbose) {
  if (!stage || !words || !size || !words[0] || words[size - 1]) return 1;
  size_t count = 0;
  for (size_t i = 0; i < size; i++) if (!words[i]) count++;
  char **argv = calloc(count + 1, sizeof(*argv));
  if (!argv) return 1;
  size_t arg = 0;
  for (size_t i = 0; i < size; i++)
    if (!i || !words[i - 1]) argv[arg++] = (char *)words + i;

  pid_t pid;
  int output[2], error;
  posix_spawn_file_actions_t actions;
  if (verbose) {
    error = posix_spawnp(&pid, argv[0], NULL, NULL, argv, environ);
  } else {
    if (pipe(output)) { free(argv); return 1; }
    error = posix_spawn_file_actions_init(&actions);
    if (!error) {
      error = posix_spawn_file_actions_addclose(&actions, output[0]);
      if (!error) error = posix_spawn_file_actions_adddup2(&actions, output[1], STDOUT_FILENO);
      if (!error) error = posix_spawn_file_actions_adddup2(&actions, output[1], STDERR_FILENO);
      if (!error && output[1] > STDERR_FILENO)
        error = posix_spawn_file_actions_addclose(&actions, output[1]);
      if (!error) error = posix_spawnp(&pid, argv[0], &actions, NULL, argv, environ);
      posix_spawn_file_actions_destroy(&actions);
    }
    close(output[1]);
    if (error) close(output[0]);
  }
  if (error) fprintf(stderr, "gtiup: %s: %s\n", argv[0], strerror(error));
  free(argv);
  if (error) return 1;
  if (!verbose) return wait_stage(pid, output[0], stage);
  int status;
  while (waitpid(pid, &status, 0) < 0) if (errno != EINTR) return 1;
  return !WIFEXITED(status) || WEXITSTATUS(status) != 0;
}

/* TLS output is copied immediately by GTI. Codes: 1 spawn/io, 2 timeout,
   3 oversized/embedded-NUL output, 4 unsuccessful termination. */
const char *manager_probe_version(const char *path, int *error) {
  static _Thread_local char result[257];
  int output[2], status = 0, reaped = 0, eof = 0;
  size_t size = 0;
  *error = 1;
  if (pipe(output)) return NULL;
  if (fcntl(output[0], F_SETFD, FD_CLOEXEC) < 0 || fcntl(output[1], F_SETFD, FD_CLOEXEC) < 0) {
    close(output[0]); close(output[1]); return NULL;
  }
  pid_t child = fork();
  if (child == 0) {
    setpgid(0, 0);
    close(output[0]);
    if (dup2(output[1], STDOUT_FILENO) < 0 || dup2(output[1], STDERR_FILENO) < 0) _exit(127);
    if (fcntl(STDOUT_FILENO, F_SETFD, 0) < 0 || fcntl(STDERR_FILENO, F_SETFD, 0) < 0) _exit(127);
    if (output[1] > STDERR_FILENO) close(output[1]);
    int null = open("/dev/null", O_RDONLY);
    if (null < 0 || dup2(null, STDIN_FILENO) < 0) _exit(127);
    if (null > STDERR_FILENO) close(null);
    execl(path, path, "--version", (char *)NULL);
    _exit(127);
  }
  close(output[1]);
  if (child < 0) { close(output[0]); return NULL; }
  (void)setpgid(child, child);
  if (fcntl(output[0], F_SETFL, O_NONBLOCK) < 0) goto failed;
  int64_t start = monotonic_ms();
  if (start < 0) goto failed;
  while (!eof || !reaped) {
    int64_t now = monotonic_ms();
    if (now < 0) goto failed;
    if (now - start >= 5000) { *error = 2; goto failed; }
    struct pollfd fd = {output[0], POLLIN, 0};
    int ready = poll(eof ? NULL : &fd, eof ? 0 : 1, 50);
    if (ready < 0 && errno != EINTR) goto failed;
    if (ready > 0 && (fd.revents & (POLLERR | POLLNVAL))) goto failed;
    if (ready > 0 && (fd.revents & (POLLIN | POLLHUP))) {
      char bytes[257];
      ssize_t count = read(output[0], bytes, sizeof(bytes));
      if (!count) eof = 1;
      else if (count > 0) {
        if ((size_t)count > 256 - size || memchr(bytes, 0, (size_t)count)) { *error = 3; goto failed; }
        memcpy(result + size, bytes, (size_t)count); size += (size_t)count;
      } else if (errno != EINTR && errno != EAGAIN) goto failed;
    }
    if (!reaped) {
      pid_t waited = waitpid(child, &status, WNOHANG);
      if (waited == child) reaped = 1;
      else if (waited < 0 && errno != EINTR) goto failed;
    }
  }
  close(output[0]);
  if (!WIFEXITED(status) || WEXITSTATUS(status) != 0) { *error = 4; return NULL; }
  result[size] = 0; *error = 0; return result;
failed:
  /* Kill the group too: a descendant must not keep the capture pipe open. */
  (void)kill(-child, SIGKILL);
  if (!reaped) {
    (void)kill(child, SIGKILL);
    while (waitpid(child, &status, 0) < 0 && errno == EINTR) {}
  }
  close(output[0]); return NULL;
}
