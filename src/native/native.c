#if defined(__linux__) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <unistd.h>

/* NUL-terminated path, or NULL on failure. Valid until the next call on this
   thread, so callers must copy it immediately. */
const char* gti_executable_path(void)
{
#ifdef __APPLE__
  static _Thread_local char* buffer      = NULL;
  static _Thread_local uint32_t capacity = 0;

  uint32_t needed                        = capacity;
  if (_NSGetExecutablePath(buffer, &needed) != 0) {
    char* grown = (char*)realloc(buffer, needed);
    if (grown == NULL)
      return NULL;
    buffer   = grown;
    capacity = needed;
    if (_NSGetExecutablePath(buffer, &needed) != 0)
      return NULL;
  }
  return buffer;
#else
  static _Thread_local char *buffer = NULL;
  static _Thread_local size_t capacity = 0;
  if (!capacity) capacity = 256;
  for (;;) {
    char *grown = realloc(buffer, capacity);
    if (!grown) return NULL;
    buffer = grown;
    ssize_t size = readlink("/proc/self/exe", buffer, capacity - 1);
    if (size < 0) return NULL;
    if ((size_t)size < capacity - 1) { buffer[size] = 0; return buffer; }
    if (capacity > SIZE_MAX / 2) return NULL;
    capacity *= 2;
  }
#endif
}

char* gti_mkdtemp(const char* pattern)
{
  // GTI lends immutable string storage. mkdtemp needs its own writable copy.
  static _Thread_local char* buffer = NULL;
  char* copy = strdup(pattern);
  if (copy == NULL)
    return NULL;
  free(buffer);
  buffer = copy;
  return mkdtemp(buffer);
}

#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>

int manager_lock_open(const char* path)
{
  return open(path,
              O_CREAT | O_RDWR | O_CLOEXEC | O_NOFOLLOW,
              S_IRUSR | S_IWUSR);
}

int manager_staged_open(const char* path)
{
  return open(path,
              O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC,
              S_IRUSR | S_IWUSR); // 0600
}

int manager_lock_exclusive(int fd)
{
  return flock(fd, LOCK_EX);
}

long manager_write_retry(int fd, const uint8_t* buffer, size_t count)
{
  ssize_t written;
  do {
    written = write(fd, buffer, count);
  } while (written < 0 && errno == EINTR);
  return written;
}

/* One NUL-delimited argument block, including argv[0]. No shell or PATH lookup. */
int manager_exec(const char *path, const uint8_t *words, size_t size)
{
  if (!path || !*path || !words || !size || words[size - 1] != 0) return EINVAL;
  size_t count = 0;
  for (size_t i = 0; i < size; ++i) if (!words[i]) ++count;
  if (!count || count > SIZE_MAX / sizeof(char *) - 1) return E2BIG;
  char **args = calloc(count + 1, sizeof(*args));
  char *storage = malloc(size);
  if (!args || !storage) { free(args); free(storage); return ENOMEM; }
  memcpy(storage, words, size);
  size_t index = 0;
  args[index++] = storage;
  for (size_t i = 0; i + 1 < size; ++i) if (!storage[i]) args[index++] = storage + i + 1;
  execv(path, args);
  int error = errno;
  free(storage); free(args);
  return error;
}

const char *manager_error_text(int code) { return strerror(code); }
