/* 批量计时驱动：语义与官方 chal.c 完全一致（同一 aesInit/aesEncryptBlock/
 * cache_hits()+25*cache_misses() 计数模型），只是从 stdin 连续读 16 字节明文，
 * 每个样本输出一行计时值，避免 10 万次 fork/exec。 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include "aes.h"
#include "cache.h"

const uint8_t key[] = {
  0xDE, 0xAD, 0xBE, 0xEF, 0xDE, 0xAD, 0xBE, 0xEF, 0xDE, 0xAD, 0xBE, 0xEF, 0xDE, 0xAD, 0xBE, 0xEF,
};

#define BLOCK_SIZE 16

int main(void)
{
  uint8_t input[BLOCK_SIZE];
  uint8_t output[BLOCK_SIZE];
  while (fread(input, 1, BLOCK_SIZE, stdin) == BLOCK_SIZE) {
    AesContext *ctxt = malloc(sizeof(AesContext));
    init_cache();
    aesInit(ctxt, key, BLOCK_SIZE);
    aesInit(ctxt, key, BLOCK_SIZE);
    aesEncryptBlock(ctxt, input, output);
    printf("%d\n", cache_hits() + 25 * cache_misses());
    free(ctxt);
  }
  return 0;
}
