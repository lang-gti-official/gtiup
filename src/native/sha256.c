#include <stdio.h>
#include <stddef.h>

#ifdef __APPLE__
#include <CommonCrypto/CommonDigest.h>
#else
#include <openssl/evp.h>
#endif

/* status: 0 success, 1 open, 2 init, 3 read, 4 update, 5 finalization.
   The result belongs to this thread and is overwritten by its next hash. */
const char* manager_sha256_file(const char* path, int* status)
{
  static _Thread_local char result[65];
  unsigned char buffer[65536];
  unsigned char digest[32];
  FILE* input = fopen(path, "rb");
  *status = 1;
  if (input == NULL) return NULL;

#ifdef __APPLE__
  CC_SHA256_CTX context;
  *status = 2;
  if (CC_SHA256_Init(&context) != 1) goto cleanup;
#else
  EVP_MD_CTX* context = EVP_MD_CTX_new();
  *status = 2;
  if (context == NULL || EVP_DigestInit_ex(context, EVP_sha256(), NULL) != 1)
    goto cleanup;
#endif

  for (;;) {
    size_t count = fread(buffer, 1, sizeof(buffer), input);
    if (count != 0) {
      *status = 4;
#ifdef __APPLE__
      if (CC_SHA256_Update(&context, buffer, (CC_LONG)count) != 1) goto cleanup;
#else
      if (EVP_DigestUpdate(context, buffer, count) != 1) goto cleanup;
#endif
    }
    if (ferror(input)) { *status = 3; goto cleanup; }
    if (feof(input)) break;
    if (count == 0) { *status = 3; goto cleanup; }
  }

  *status = 5;
#ifdef __APPLE__
  if (CC_SHA256_Final(digest, &context) != 1) goto cleanup;
#else
  unsigned int size = 0;
  if (EVP_DigestFinal_ex(context, digest, &size) != 1 || size != sizeof(digest))
    goto cleanup;
#endif
  const char* hex = "0123456789abcdef";
  for (size_t i = 0; i < sizeof(digest); ++i) {
    result[2 * i] = hex[digest[i] >> 4];
    result[2 * i + 1] = hex[digest[i] & 15];
  }
  result[64] = '\0';
  *status = 0;

cleanup:
#ifndef __APPLE__
  EVP_MD_CTX_free(context);
#endif
  if (fclose(input) != 0 && *status == 0) *status = 3;
  return *status == 0 ? result : NULL;
}
