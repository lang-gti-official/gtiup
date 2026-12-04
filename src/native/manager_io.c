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
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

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
