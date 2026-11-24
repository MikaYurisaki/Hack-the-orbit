/*
 * satctl —— 地面段运维工具（root 所有，通过 sudo 免密调用）。
 *
 * 缺陷：子命令参数被直接拼进 /bin/sh -c 的命令串，没有任何转义。
 * 值班人员用 sudo 免密跑它，所以注入的那条命令同样以 root 执行。
 * 这在真实地面站软件里非常常见：运维脚本为了方便调用 shell，
 * 把"参数"和"命令"混在了同一个字符串里。
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: satctl <ping|status|dump> [arg]\n");
        return 1;
    }

    char cmd[1024];
    if (strcmp(argv[1], "ping") == 0) {
        const char *host = argc > 2 ? argv[2] : "127.0.0.1";
        snprintf(cmd, sizeof(cmd), "/bin/ping -c 1 -W 1 %s", host);
    } else if (strcmp(argv[1], "status") == 0) {
        snprintf(cmd, sizeof(cmd), "/bin/cat /etc/satctl/station.conf");
    } else if (strcmp(argv[1], "dump") == 0) {
        snprintf(cmd, sizeof(cmd), "/usr/bin/tail -n 20 /var/log/satctl.log");
    } else {
        fprintf(stderr, "satctl: unknown subcommand '%s'\n", argv[1]);
        return 1;
    }

    /* 巡检任务要读 /etc/satctl；值班人员用 sudo 免密调用，所以这里以 root 运行 */
    return system(cmd);
}
