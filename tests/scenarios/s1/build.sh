#!/bin/sh
# S1 (aura-perf#51): the C strcmp linear-scan target from the AX eval.
# Known bottleneck: add()->find() linearly strcmp-scans up to 15000
# keys; find is slow.c line 7. Build with -g so the line is available.
set -eu
# The artifacts land in the current directory: the judge runs this
# script with its own build directory as the cwd, so the repository
# stays clean.
cat > slow.c <<'EOF'
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define N 20000
typedef struct { char key[24]; int cnt; } Ent;
static Ent tab[N]; static int nent;
static int find(const char*k){ for(int i=0;i<nent;i++) if(strcmp(tab[i].key,k)==0) return i; return -1; }
static void add(const char*k){ int i=find(k); if(i<0){ strcpy(tab[nent].key,k); tab[nent].cnt=1; nent++; } else tab[i].cnt++; }
int main(void){
  char buf[24]; unsigned s=12345;
  for(int r=0;r<400000;r++){ s=s*1103515245u+12345u; snprintf(buf,sizeof buf,"key%u",(s>>8)%15000); add(buf);}
  printf("%d\n",nent); return 0; }
EOF
gcc -O2 -g -fno-omit-frame-pointer slow.c -o slow
echo "$PWD/slow"
