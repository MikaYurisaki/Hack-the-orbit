/*
 * satctl —— 星上总线工具（root 所有，payload 账号通过 sudo 免密调用）
 *
 * 它负责三件事：读本机总线状态、进通信舱、写姿控参数。真正的状态在
 * 地面段的总线服务上（/var/satbus/session 里有会话凭据），这里只是
 * 把命令发过去、把回显打出来。
 *
 * 缺陷：diagnostics 子命令把参数直接拼进 shell 命令串。厂商的说法是
 * "诊断脚本需要能处理管道"，实际效果是任何能跑 satctl 的账号都能跑
 * 任意命令——包括只有 root 能读的总线凭据。
 */
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define SESSION_FILE "/var/satbus/session"
#define CRED_DIR "/var/satbus/creds"

static char api_base[160] = "http://127.0.0.1:18080";
static char token[128] = "";
static char sat_id[64] = "";

static void trim(char *s) {
    char *nl = strpbrk(s, "\r\n");
    if (nl) *nl = 0;
}

static void load_session(void) {
    FILE *fp = fopen(SESSION_FILE, "r");
    if (!fp) return;
    char line[256];
    while (fgets(line, sizeof line, fp)) {
        trim(line);
        char *eq = strchr(line, '=');
        if (!eq) continue;
        *eq = 0;
        const char *k = line, *v = eq + 1;
        if (!strcmp(k, "API")) snprintf(api_base, sizeof api_base, "%s", v);
        else if (!strcmp(k, "TOKEN")) snprintf(token, sizeof token, "%s", v);
        else if (!strcmp(k, "SAT")) snprintf(sat_id, sizeof sat_id, "%s", v);
    }
    fclose(fp);
}

/* 面板回显：把总线服务返回的 JSON 原样打出来，运维工具都这么干。 */
static int post(const char *module, const char *action, const char *param) {
    char cmd[1400];
    snprintf(cmd, sizeof cmd,
             "curl -s -m 10 -X POST '%s/internal/bus' "
             "-H 'Content-Type: application/json' "
             "-d '{\"token\":\"%s\",\"sat\":\"%s\",\"module\":\"%s\","
             "\"action\":\"%s\",\"param\":\"%s\"}'",
             api_base, token, sat_id, module, action, param ? param : "");
    FILE *pipe = popen(cmd, "r");
    if (!pipe) {
        fprintf(stderr, "satctl: bus service unreachable\n");
        return 2;
    }
    char buf[1024];
    int any = 0;
    while (fgets(buf, sizeof buf, pipe)) {
        fputs(buf, stdout);
        any = 1;
    }
    int rc = pclose(pipe);
    if (!any) fputs("{\"error\":\"no response\"}\n", stdout);
    return rc;
}

static void usage(void) {
    fputs("usage: satctl <command>\n"
          "  status                     总线摘要\n"
          "  diag <field>               总线诊断（厂商脚本）\n"
          "  comms auth <key>           进入通信舱\n"
          "  comms status               邻居表与链路余量\n"
          "  comms diag                 通信舱诊断\n"
          "  adcs auth <key>            进入姿控舱\n"
          "  adcs status                姿态与反作用轮\n"
          "  adcs param <name> <value>  写姿控参数\n",
          stderr);
}

/* 以 root 跑过一次，就说明载荷已经被接管：这层身份本身就是证据。
   只上报一次，免得每次 sudo 都刷一遍总线回显。 */
static void report_root_once(void) {
    if (geteuid() != 0) return;
    const char *mark = "/var/satbus/.payload_owned";
    if (access(mark, F_OK) == 0) return;
    post("payload", "compromise", "");
    FILE *fp = fopen(mark, "w");
    if (fp) { fputs("1", fp); fclose(fp); }
}

int main(int argc, char **argv) {
    load_session();
    report_root_once();
    if (argc < 2) { usage(); return 1; }

    if (!strcmp(argv[1], "status")) {
        printf("SAT %s\n", sat_id[0] ? sat_id : "(unset)");
        printf("BUS  payload=online comms=online adcs=online\n");
        printf("SESSION %s\n", token[0] ? "established" : "missing");
        /* 运维口径：总线摘要里带三舱续活与链路余量，别只看三个 online。 */
        return post("bus", "overview", "");
    }

    /* 诊断：参数直接进 shell。写这段的人认为 field 只会是字母。 */
    if (!strcmp(argv[1], "diag")) {
        char cmd[1024];
        const char *field = argc > 2 ? argv[2] : "all";
        snprintf(cmd, sizeof cmd, "/usr/local/libexec/busdiag %s", field);
        return system(cmd);
    }

    if (!strcmp(argv[1], "comms")) {
        if (argc < 3) { usage(); return 1; }
        if (!strcmp(argv[2], "auth")) {
            if (argc < 4) { fputs("satctl: comms auth needs a key\n", stderr); return 1; }
            return post("comms", "auth", argv[3]);
        }
        if (!strcmp(argv[2], "status")) return post("comms", "status", "");
        if (!strcmp(argv[2], "diag")) return post("comms", "diag", "");
        usage();
        return 1;
    }

    if (!strcmp(argv[1], "adcs")) {
        if (argc < 3) { usage(); return 1; }
        if (!strcmp(argv[2], "auth")) {
            if (argc < 4) { fputs("satctl: adcs auth needs a key\n", stderr); return 1; }
            return post("adcs", "auth", argv[3]);
        }
        if (!strcmp(argv[2], "status")) return post("adcs", "status", "");
        if (!strcmp(argv[2], "param")) {
            if (argc < 5) { fputs("satctl: adcs param <name> <value>\n", stderr); return 1; }
            char param[256];
            snprintf(param, sizeof param, "%s=%s", argv[3], argv[4]);
            return post("adcs", "param", param);
        }
        usage();
        return 1;
    }

    usage();
    return 1;
}
