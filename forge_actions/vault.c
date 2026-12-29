#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include <fang_openssl_backend/selection.h>
#include <openssl/crypto.h>
#include <openssl/err.h>
#include <openssl/evp.h>
#include <openssl/rand.h>

enum {
    KEY_BYTES = 32,
    NONCE_BYTES = 12,
    TAG_BYTES = 16,
    OVERHEAD = NONCE_BYTES + TAG_BYTES,
    MAX_PLAIN = 1024,
    MAX_AAD = 160
};

// GCM has no padding. Keep the provider's tentative output local until
// finalization authenticates the whole record, including the caller's AAD.
static bool aes_gcm(bool encrypt, const uint8_t *key, const uint8_t *nonce,
                    const uint8_t *aad, size_t aad_len, const uint8_t *input,
                    size_t len, uint8_t *output, uint8_t *tag) {
    uint8_t work[MAX_PLAIN + EVP_MAX_BLOCK_LENGTH];
    int written = 0, tail = 0;
    EVP_CIPHER_CTX *ctx = EVP_CIPHER_CTX_new();
    bool ok = ctx != NULL
        && EVP_CipherInit_ex2(ctx, EVP_aes_256_gcm(), NULL, NULL, encrypt, NULL) == 1
        && EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_AEAD_SET_IVLEN, NONCE_BYTES, NULL) == 1
        && EVP_CipherInit_ex2(ctx, NULL, key, nonce, encrypt, NULL) == 1
        && EVP_CipherUpdate(ctx, NULL, &written, aad, (int)aad_len) == 1
        && EVP_CipherUpdate(ctx, work, &written, input, (int)len) == 1
        && written == (int)len
        && (encrypt || EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_AEAD_SET_TAG, TAG_BYTES, tag) == 1)
        && EVP_CipherFinal_ex(ctx, work + len, &tail) == 1 && tail == 0
        && (!encrypt || EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_AEAD_GET_TAG, TAG_BYTES, tag) == 1);
    if (ok) memcpy(output, work, len);
    OPENSSL_cleanse(work, sizeof(work));
    EVP_CIPHER_CTX_free(ctx);
    if (!ok) ERR_clear_error();
    return ok;
}

// The slice lengths are checked again here before pointer arithmetic and
// conversion to EVP's int lengths. Wire order is nonce, ciphertext, tag.
bool rf_vault_seal(const uint8_t *key, size_t key_len, const uint8_t *aad, size_t aad_len,
                   const uint8_t *plain, size_t plain_len, uint8_t *sealed, size_t sealed_len) {
    if (!key || key_len != KEY_BYTES || !aad || !aad_len || aad_len > MAX_AAD ||
        !plain || !plain_len || plain_len > MAX_PLAIN || !sealed ||
        sealed_len != plain_len + OVERHEAD) return false;
    if (RAND_bytes(sealed, NONCE_BYTES) != 1) {
        OPENSSL_cleanse(sealed, sealed_len);
        ERR_clear_error();
        return false;
    }
    bool ok = aes_gcm(true, key, sealed, aad, aad_len, plain, plain_len,
                      sealed + NONCE_BYTES, sealed + NONCE_BYTES + plain_len);
    if (!ok) OPENSSL_cleanse(sealed, sealed_len);
    return ok;
}

bool rf_vault_open(const uint8_t *key, size_t key_len, const uint8_t *aad, size_t aad_len,
                   const uint8_t *sealed, size_t sealed_len, uint8_t *plain, size_t plain_len) {
    if (!key || key_len != KEY_BYTES || !aad || !aad_len || aad_len > MAX_AAD ||
        !plain || !plain_len || plain_len > MAX_PLAIN || !sealed ||
        sealed_len != plain_len + OVERHEAD) return false;
    uint8_t tag[TAG_BYTES];
    memcpy(tag, sealed + NONCE_BYTES + plain_len, sizeof(tag));
    bool ok = aes_gcm(false, key, sealed, aad, aad_len, sealed + NONCE_BYTES,
                      plain_len, plain, tag);
    OPENSSL_cleanse(tag, sizeof(tag));
    if (!ok) OPENSSL_cleanse(plain, plain_len);
    return ok;
}

// Temporary adapter until fang-crypto exposes an incremental file digest.
// Input is an application-owned path to an exclusively created staged file.
#include <stdio.h>
bool rf_blob_digest(const uint8_t *path, size_t len, uint8_t *out, size_t cap) {
    if (!path || !out || cap != 64 || len < 2 || len > 4096 ||
        path[len-1] != 0 || memchr(path,0,len-1)) return false;
    FILE *f = fopen((const char *)path, "rb");
    if (!f) return false;
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    bool ok = ctx && EVP_DigestInit_ex(ctx, EVP_sha256(), NULL) == 1;
    unsigned char buf[16384], digest[EVP_MAX_MD_SIZE];
    unsigned int size = 0;
    while (ok) {
        size_t n = fread(buf, 1, sizeof(buf), f);
        if (n == 0) { ok = feof(f) && !ferror(f); break; }
        ok = EVP_DigestUpdate(ctx, buf, n) == 1;
    }
    ok = ok && EVP_DigestFinal_ex(ctx, digest, &size) == 1 && size == 32;
    EVP_MD_CTX_free(ctx);
    if (fclose(f) != 0 || !ok) return false;
    const char hex[] = "0123456789abcdef";
    for (size_t i = 0; i < 32; ++i) {
        out[i*2] = hex[digest[i] >> 4];
        out[i*2+1] = hex[digest[i] & 15];
    }
    return true;
}
