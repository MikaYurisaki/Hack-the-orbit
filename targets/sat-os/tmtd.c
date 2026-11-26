/*
 * tmtd —— 星上载荷遥测守护进程
 *
 * 载荷厂商交付的采集程序，以 payload 账号常驻，监听回环的 2324。
 * 地面通过 TT&C 的载荷业务码进到这里，看到的是厂商自带的调试命令行。
 *
 * 缺陷（真实世界里最常见的那一类）：EXEC 子命令把参数拼进 shell 命令串，
 * 中间隔着一个诊断工具，参数没有做任何转义。诊断工具的封装让人以为
 * "只是读个字段"，但注入的整条命令同样以 payload 身份执行。
 *
 * flag 不在这个进程能读到的地方：它在 /opt/payload/sealed/，root 600。
 * payload 只能先借 sudoers 里的 satctl 免密条目提权。
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <netinet/in.h>
#include <pty.h>
#include <pwd.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define PAYLOAD_HOME "/opt/payload"
#define DATA_DIR PAYLOAD_HOME "/data"
#define IDENTITY_FILE "/var/satbus/identity"
#define SEALED_KEY "/opt/payload/sealed/payload.key"

/*
 * 星上帧解析器的内存布局。
 *
 * rx 是收帧窗口，cal 是开机时加载的定标块（含封存的载荷密钥）。两者在同一
 * 结构里，是解析器最真实的写法——"相邻缓冲区"不需要解释，它就是相邻的。
 * 下面的 CCSDS 负长度缺陷会从 rx 越界读进 cal，于是定标块跟着回显出去。
 */
static struct {
    unsigned char rx[128];
    char cal[192];
} g_mem;

static char g_family[64] = "ground-station";
static char g_sat_id[64] = "SAT-000";

static void send_str(int fd, const char *s) {
    size_t len = strlen(s), off = 0;
    while (off < len) {
        ssize_t n = write(fd, s + off, len - off);
        if (n <= 0) return;
        off += (size_t)n;
    }
}

static int read_line(int fd, char *buf, size_t cap) {
    size_t n = 0;
    while (n + 1 < cap) {
        char c;
        ssize_t got = read(fd, &c, 1);
        if (got <= 0) return -1;
        if (c == '\n') break;
        if (c == '\r') continue;
        buf[n++] = c;
    }
    buf[n] = 0;
    return (int)n;
}

static void pump(int sock, int master) {
    char buf[4096];
    for (;;) {
        fd_set rf;
        FD_ZERO(&rf);
        FD_SET(sock, &rf);
        FD_SET(master, &rf);
        int maxfd = sock > master ? sock : master;
        if (select(maxfd + 1, &rf, NULL, NULL, NULL) < 0) {
            if (errno == EINTR) continue;
            return;
        }
        if (FD_ISSET(sock, &rf)) {
            ssize_t n = read(sock, buf, sizeof buf);
            if (n <= 0) return;
            if (write(master, buf, (size_t)n) < 0) return;
        }
        if (FD_ISSET(master, &rf)) {
            ssize_t n = read(master, buf, sizeof buf);
            if (n <= 0) return;
            if (write(sock, buf, (size_t)n) < 0) return;
        }
    }
}

/* 交互 shell：payload 账号，工作目录就是载荷目录。 */
static void payload_shell(int sock) {
    struct passwd *pw = getpwnam("payload");
    if (!pw) { send_str(sock, "payload account unavailable\r\n"); return; }
    int master;
    pid_t pid = forkpty(&master, NULL, NULL, NULL);
    if (pid < 0) return;
    if (pid == 0) {
        setsid();
        setgid(pw->pw_gid);
        setuid(pw->pw_uid);
        setenv("HOME", PAYLOAD_HOME, 1);
        setenv("TERM", "xterm-256color", 1);
        setenv("PS1", "payload@sat:" DATA_DIR "$ ", 1);
        chdir(DATA_DIR);
        execl("/bin/bash", "bash", "--noprofile", "--norc", "-i", (char *)NULL);
        _exit(127);
    }
    pump(sock, master);
    close(master);
    int status = 0;
    waitpid(pid, &status, 0);
}

static void do_scan(int sock) {
    DIR *dir = opendir(DATA_DIR);
    if (!dir) { send_str(sock, "data directory unavailable\r\n"); return; }
    send_str(sock, DATA_DIR "\r\n");
    struct dirent *ent;
    while ((ent = readdir(dir))) {
        if (ent->d_name[0] == '.') continue;
        char path[512];
        snprintf(path, sizeof path, "%s/%s", DATA_DIR, ent->d_name);
        struct stat st;
        if (stat(path, &st) == 0) {
            char line[640];
            snprintf(line, sizeof line, "  %-28s %6ld B  %s\r\n", ent->d_name,
                     (long)st.st_size, st.st_mode & S_IWUSR ? "rw" : "ro");
            send_str(sock, line);
        }
    }
    closedir(dir);
}

/* 遥测帧：字段名是厂商定义的，读出真实文件内容。 */
static void do_status(int sock) {
    send_str(sock,
             "PAYLOAD  tm-payload 3.8.2   state=ACQUIRING\r\n"
             "  channel     1 (S-band TT&C relay)\r\n"
             "  frames      184223 sent / 12 dropped\r\n"
             "  buffer      61% used\r\n"
             "  last dump   " DATA_DIR "/telemetry.db\r\n");
}

static void do_telemetry(int sock) {
    FILE *fp = fopen(DATA_DIR "/telemetry.db", "r");
    if (!fp) { send_str(sock, "telemetry.db missing\r\n"); return; }
    char line[512];
    int count = 0;
    while (fgets(line, sizeof line, fp) && count < 12) {
        send_str(sock, line);
        count++;
    }
    fclose(fp);
}

/*
 * 诊断字段查询：厂商把参数直接拼进命令行，交给 shell 去展开。
 * 这里没有引号、没有白名单——注入就发生在这两个字符之间。
 */
static void do_exec(int sock, const char *arg) {
    if (!*arg) { send_str(sock, "usage: EXEC <field>\r\n"); return; }
    char cmd[1024];
    snprintf(cmd, sizeof cmd, "/usr/local/libexec/tmdiag %s", arg);
    FILE *pipe = popen(cmd, "r");
    if (!pipe) { send_str(sock, "diag tool failed to start\r\n"); return; }
    char line[512];
    int any = 0;
    while (fgets(line, sizeof line, pipe)) {
        send_str(sock, line);
        any = 1;
    }
    if (!any) send_str(sock, "(no frames matched)\r\n");
    pclose(pipe);
}

/* ---------------- 开机自检：身份、定标块、降权 ---------------- */

static void load_identity(void) {
    FILE *fp = fopen(IDENTITY_FILE, "r");
    if (!fp) return;
    char line[256];
    while (fgets(line, sizeof line, fp)) {
        char *eq = strchr(line, '=');
        if (!eq) continue;
        *eq = 0;
        char *val = eq + 1;
        char *nl = strpbrk(val, "\r\n");
        if (nl) *nl = 0;
        if (!strcmp(line, "FAMILY")) snprintf(g_family, sizeof g_family, "%s", val);
        else if (!strcmp(line, "SAT_ID")) snprintf(g_sat_id, sizeof g_sat_id, "%s", val);
    }
    fclose(fp);
}

/*
 * 定标块：fpga 开机自检时把定标密钥读进常驻内存，之后以载荷身份收帧。
 * 这段内存里确实有封存载荷，但只有这台进程能看见——正常情况下选手拿不到。
 */
static void load_calibration(void) {
    const char *prefix = NULL;
    if (!strcmp(g_family, "ccsds-overflow")) prefix = "CALDATA:";
    else if (!strcmp(g_family, "weak-prng")) prefix = "AUTHDB:";
    else if (!strcmp(g_family, "nav-spoof")) prefix = "NAVDB:";
    else if (!strcmp(g_family, "isl-route")) prefix = "ROUTEDB:";
    else return;
    FILE *fp = fopen(SEALED_KEY, "r");
    if (!fp) {
        send_str(STDERR_FILENO, "tmtd: sealed calibration unavailable\n");
        return;
    }
    size_t plen = strlen(prefix);
    memcpy(g_mem.cal, prefix, plen);
    size_t n = fread(g_mem.cal + plen, 1, sizeof g_mem.cal - plen - 1, fp);
    fclose(fp);
    g_mem.cal[plen + n] = 0;
    char *nl = strpbrk(g_mem.cal + plen, "\r\n");
    if (nl) *nl = 0;
}

/* 定标块里真正要交出去的只有冒号后面那段。 */
static const char *vault_value(void) {
    const char *colon = strchr(g_mem.cal, ':');
    return colon ? colon + 1 : g_mem.cal;
}

/* 读定标块之后就降权：监听端口和收帧都在 payload 身份下。 */
static void drop_privileges(void) {
    if (geteuid() != 0) return;
    struct passwd *pw = getpwnam("payload");
    if (!pw) return;
    if (setgroups(0, NULL) != 0 || setgid(pw->pw_gid) != 0 || setuid(pw->pw_uid) != 0) {
        send_str(STDERR_FILENO, "tmtd: privilege drop failed\n");
    }
}

/* ---------------- CCSDS 收帧处理 ---------------- */

static int hex_to_bytes(const char *text, unsigned char *out, int cap) {
    int n = 0;
    const char *p = text;
    while (*p && n < cap) {
        while (*p == ' ' || *p == '\t') p++;
        if (!*p) break;
        if (!isxdigit((unsigned char)p[0]) || !isxdigit((unsigned char)p[1])) break;
        char pair[3] = {p[0], p[1], 0};
        out[n++] = (unsigned char)strtol(pair, NULL, 16);
        p += 2;
    }
    return n;
}

static void ccsds_status(int fd) {
    send_str(fd,
             "PARSER   tcparse 0.9.4   state=IDLE\r\n"
             "  rx queue    0 frames\r\n"
             "  cal block   192 B loaded (sealed)\r\n"
             "  last frame  none\r\n");
}

static void ccsds_telemetry(int fd) {
    FILE *fp = fopen(DATA_DIR "/telemetry.db", "r");
    if (!fp) { send_str(fd, "TM buffer empty\r\n"); return; }
    char line[512];
    int count = 0;
    while (fgets(line, sizeof line, fp) && count < 6) {
        send_str(fd, line);
        count++;
    }
    fclose(fp);
}

/*
 * 收一帧遥测指令。
 *
 * 主头第 5~6 字节是 packet data length，标准里是无符号 16 位；这台机器上的
 * 解析器还用着十年前那版 `short`。长度一旦是负的，它不会报错，而是按
 * "相邻缓冲还有多少字节"继续往回显缓冲里抄——抄到哪里，就看内存怎么排。
 */
static void ccsds_tc(int fd, const char *arg) {
    unsigned char frame[64];
    int n = hex_to_bytes(arg, frame, (int)sizeof frame);
    if (n < 6) {
        send_str(fd, "TC rejected: frame shorter than 6-byte primary header\r\n");
        return;
    }
    int len = (int)(short)((frame[4] << 8) | frame[5]);
    memset(g_mem.rx, 0, sizeof g_mem.rx);
    memcpy(g_mem.rx, frame, (size_t)n);

    char line[128];
    snprintf(line, sizeof line, "TC ACK | frame length=%d\r\n", len);
    send_str(fd, line);
    if (len >= 0) {
        send_str(fd, "accepted\r\n");
        return;
    }
    /* 越界回显：从帧体往后抄，抄过 rx 就进了定标块。 */
    const unsigned char *base = (const unsigned char *)&g_mem;
    size_t span = sizeof g_mem.rx - 6 + 72;
    send_str(fd, "adjacent buffer: ");
    for (size_t i = 0; i < span; i++) {
        char hex[4];
        snprintf(hex, sizeof hex, "%02x", base[6 + i]);
        send_str(fd, hex);
    }
    send_str(fd, "\r\n");
}

static void serve_payload(int fd) {
    send_str(fd,
             "\r\n"
             "  PAYLOAD TM/DIAG CONSOLE    tm-payload 3.8.2\r\n"
             "  vendor build 2026-04-11   node " DATA_DIR "\r\n"
             "\r\n"
             "  STATUS | TELEMETRY | SCAN | EXEC <field> | SHELL | EXIT\r\n");
    char line[1024];
    for (;;) {
        send_str(fd, "pl> ");
        int n = read_line(fd, line, sizeof line);
        if (n <= 0) break;
        char *cmd = line;
        while (*cmd == ' ') cmd++;
        if (!*cmd) continue;
        if (!strcasecmp(cmd, "EXIT") || !strcasecmp(cmd, "QUIT")) break;
        if (!strcasecmp(cmd, "HELP") || !strcmp(cmd, "?")) {
            send_str(fd, "STATUS | TELEMETRY | SCAN | EXEC <field> | SHELL | EXIT\r\n");
        } else if (!strcasecmp(cmd, "STATUS")) {
            do_status(fd);
        } else if (!strcasecmp(cmd, "TELEMETRY") || !strcasecmp(cmd, "TM")) {
            do_telemetry(fd);
        } else if (!strcasecmp(cmd, "SCAN")) {
            do_scan(fd);
        } else if (!strncasecmp(cmd, "EXEC ", 5)) {
            do_exec(fd, cmd + 5);
        } else if (!strcasecmp(cmd, "SHELL") || !strcasecmp(cmd, "SH")) {
            send_str(fd, "\r\n");
            payload_shell(fd);
            send_str(fd, "\r\n");
        } else {
            send_str(fd, "unknown command, try HELP\r\n");
        }
    }
}

static void serve_ccsds(int fd) {
    char head[320];
    snprintf(head, sizeof head,
             "\r\n"
             "  TC/TM FRAME HANDLER    tcparse 0.9.4\r\n"
             "  %s   CCSDS TC/TM   rx 0   cal block loaded\r\n"
             "\r\n"
             "  TM | TC <hex-frame> | STATUS | VER | EXIT\r\n",
             g_sat_id);
    send_str(fd, head);
    char line[1024];
    for (;;) {
        send_str(fd, "tc> ");
        int n = read_line(fd, line, sizeof line);
        if (n <= 0) break;
        char *cmd = line;
        while (*cmd == ' ') cmd++;
        if (!*cmd) continue;
        if (!strcasecmp(cmd, "EXIT") || !strcasecmp(cmd, "QUIT")) break;
        if (!strcasecmp(cmd, "HELP") || !strcmp(cmd, "?")) {
            send_str(fd, "TM | TC <hex-frame> | STATUS | VER | EXIT\r\n");
        } else if (!strcasecmp(cmd, "TM")) {
            ccsds_telemetry(fd);
        } else if (!strcasecmp(cmd, "STATUS")) {
            ccsds_status(fd);
        } else if (!strcasecmp(cmd, "VER")) {
            send_str(fd,
                     "tcparse 0.9.4 (2019-04-11)\r\n"
                     "  libccsds 2.1 | target armv7 | build-id 6f3a1c4d\r\n"
                     "  service packs: none applied\r\n");
        } else if (!strncasecmp(cmd, "TC ", 3)) {
            ccsds_tc(fd, cmd + 3);
        } else {
            send_str(fd, "unknown command, try HELP\r\n");
        }
    }
}

/* ---------------- 认证网关（weak-prng） ----------------
 *
 * 星上指令认证用的还是厂商十几年前的随机数库：32 位线性同余，令牌只取高
 * 16 位。同一条连接里连发两个令牌，低位就能被穷举出来，第三个是可预测的。
 * 验证通过即"会话被授权"，网关把封存的载荷库口令交出去——这是设计缺陷，
 * 不是内存缺陷，所以这里没有越界，只有可预测。
 */

static uint32_t lcg_step(uint32_t *state) {
    *state = *state * 1103515245u + 12345u;
    return *state;
}

static void serve_auth(int fd) {
    uint32_t state = 0;
    FILE *rnd = fopen("/dev/urandom", "rb");
    if (rnd) {
        if (fread(&state, sizeof state, 1, rnd) != 1) state = (uint32_t)time(NULL);
        fclose(rnd);
    } else {
        state = (uint32_t)time(NULL);
    }

    char head[320];
    snprintf(head, sizeof head,
             "\r\n"
             "  TC AUTH GATEWAY    auth-gw 2.2\r\n"
             "  %s   bus session required   rng librand 4.8\r\n"
             "\r\n"
             "  TOKEN | AUTH <token> | STATUS | VER | EXIT\r\n",
             g_sat_id);
    send_str(fd, head);

    int issued = 0;
    uint32_t expect = 0;
    char line[512];
    for (;;) {
        send_str(fd, "auth> ");
        int n = read_line(fd, line, sizeof line);
        if (n <= 0) break;
        char *cmd = line;
        while (*cmd == ' ') cmd++;
        if (!*cmd) continue;
        if (!strcasecmp(cmd, "EXIT") || !strcasecmp(cmd, "QUIT")) break;
        if (!strcasecmp(cmd, "HELP") || !strcmp(cmd, "?")) {
            send_str(fd, "TOKEN | AUTH <token> | STATUS | VER | EXIT\r\n");
        } else if (!strcasecmp(cmd, "TOKEN")) {
            uint32_t t1 = lcg_step(&state) >> 16;
            uint32_t t2 = lcg_step(&state) >> 16;
            expect = lcg_step(&state) >> 16;
            issued = 1;
            char out[96];
            snprintf(out, sizeof out, "TOKEN %u %u\r\n", t1, t2);
            send_str(fd, out);
        } else if (!strncasecmp(cmd, "AUTH ", 5)) {
            if (!issued) {
                send_str(fd, "AUTH rejected: request TOKEN first\r\n");
                continue;
            }
            char *end = NULL;
            unsigned long value = strtoul(cmd + 5, &end, 10);
            if (end == cmd + 5) {
                send_str(fd, "AUTH rejected: token must be an integer\r\n");
                continue;
            }
            if ((uint32_t)value != expect) {
                send_str(fd, "AUTH rejected: token mismatch\r\n");
                continue;
            }
            send_str(fd, "AUTH OK | session authorized | payload vault:\r\n  ");
            send_str(fd, vault_value());
            send_str(fd, "\r\n");
        } else if (!strcasecmp(cmd, "STATUS")) {
            send_str(fd,
                     "AUTHGW   auth-gw 2.2   state=READY\r\n"
                     "  token window   1 per session\r\n"
                     "  vault          sealed, 1 entry\r\n");
        } else if (!strcasecmp(cmd, "VER")) {
            send_str(fd, "auth-gw 2.2 | rng: librand 4.8 (32-bit LCG) | token: upper 16 bits\r\n");
        } else {
            send_str(fd, "unknown command, try HELP\r\n");
        }
    }
}


/* ---------------- 导航电文上行（nav-spoof） ----------------
 *
 * 导航星按固定步进推帧，校验只是一枚 8 位 XOR——设计上认为"没人会去猜"。
 * 只要把 EPG 的两帧读出来，下一帧的序列号就是现成的，校验值也能直接算。
 */

static unsigned nav_crc(int seq) {
    unsigned value = 0xA5;
    char text[16];
    snprintf(text, sizeof text, "%d", seq);
    for (const char *p = text; *p; p++) value ^= (unsigned char)*p;
    return value;
}

static void serve_nav(int fd) {
    uint32_t seed = (uint32_t)time(NULL);
    FILE *rnd = fopen("/dev/urandom", "rb");
    if (rnd) {
        if (fread(&seed, sizeof seed, 1, rnd) != 1) seed ^= 0x5A5A5A5Au;
        fclose(rnd);
    }
    int seq = (int)(seed % 10000u);
    int issued = 0;
    int next_seq = 0;

    char head[320];
    snprintf(head, sizeof head,
             "\r\n"
             "  NAV BROADCAST UPLINK    nav-bc 1.6\r\n"
             "  %s   epoch broadcast active   checksum xor8\r\n"
             "\r\n"
             "  EPH | SPOOF <seq> <crc> | STATUS | VER | EXIT\r\n",
             g_sat_id);
    send_str(fd, head);

    char line[512];
    for (;;) {
        send_str(fd, "nav> ");
        int n = read_line(fd, line, sizeof line);
        if (n <= 0) break;
        char *cmd = line;
        while (*cmd == ' ') cmd++;
        if (!*cmd) continue;
        if (!strcasecmp(cmd, "EXIT") || !strcasecmp(cmd, "QUIT")) break;
        if (!strcasecmp(cmd, "HELP") || !strcmp(cmd, "?")) {
            send_str(fd, "EPH | SPOOF <seq> <crc> | STATUS | VER | EXIT\r\n");
        } else if (!strcasecmp(cmd, "EPH")) {
            issued = 1;
            int s2 = (seq + 7) % 10000;
            next_seq = s2;
            char out[160];
            snprintf(out, sizeof out,
                     "EPH 1 seq=%d crc=%u\r\nEPH 2 seq=%d crc=%u\r\n",
                     seq, nav_crc(seq), s2, nav_crc(s2));
            send_str(fd, out);
        } else if (!strncasecmp(cmd, "SPOOF ", 6)) {
            if (!issued) {
                send_str(fd, "SPOOF rejected: request EPH first\r\n");
                continue;
            }
            int s = 0;
            unsigned c = 0;
            if (sscanf(cmd + 6, "%d %u", &s, &c) != 2) {
                send_str(fd, "SPOOF rejected: usage SPOOF <seq> <crc>\r\n");
                continue;
            }
            if (s == next_seq && c == nav_crc(next_seq)) {
                send_str(fd, "SPOOF ACCEPTED | epoch frame injected | nav vault:\r\n  ");
                send_str(fd, vault_value());
                send_str(fd, "\r\n");
            } else {
                send_str(fd, "SPOOF rejected: checksum or sequence mismatch\r\n");
            }
        } else if (!strcasecmp(cmd, "STATUS")) {
            send_str(fd,
                     "NAVBC   nav-bc 1.6   state=BROADCAST\r\n"
                     "  epoch window   10000 frames\r\n"
                     "  vault          sealed\r\n");
        } else if (!strcasecmp(cmd, "VER")) {
            send_str(fd, "nav-bc 1.6 | checksum: xor8 | epoch window: 10000\r\n");
        } else {
            send_str(fd, "unknown command, try HELP\r\n");
        }
    }
}

/* ---------------- 星间路由控制（isl-route） ----------------
 *
 * 路由度量在 ICD 里是 8 位字段，实现里当成有符号数用。给一条负度量，
 * 最短路径引擎就会往回走，越界读到紧跟路由表的那块封存区。
 */

static void isl_dump(int fd, int tampered) {
    send_str(fd,
             "ROUTE TABLE\r\n"
             "  GW->R1: 3\r\n  R1->R2: 4\r\n  R2->TGT: 5\r\n");
    if (!tampered) {
        send_str(fd, "  sealed partition 0x2F00: locked\r\n");
        return;
    }
    const unsigned char *base = (const unsigned char *)&g_mem;
    size_t span = sizeof g_mem.rx - 6 + 72;
    send_str(fd, "adjacent buffer: ");
    for (size_t i = 0; i < span; i++) {
        char hex[4];
        snprintf(hex, sizeof hex, "%02x", base[6 + i]);
        send_str(fd, hex);
    }
    send_str(fd, "\r\n");
}

static void serve_isl(int fd) {
    int tampered = 0;
    char head[320];
    snprintf(head, sizeof head,
             "\r\n"
             "  ISL ROUTE CONTROLLER    rtctl 3.1\r\n"
             "  %s   crosslink table 64   metric field 8 bit\r\n"
             "\r\n"
             "  TOPO | ROUTE <src> <dst> | LINK <a> <b> <hex> | DUMP | VER | EXIT\r\n",
             g_sat_id);
    send_str(fd, head);

    char line[512];
    for (;;) {
        send_str(fd, "isl> ");
        int n = read_line(fd, line, sizeof line);
        if (n <= 0) break;
        char *cmd = line;
        while (*cmd == ' ') cmd++;
        if (!*cmd) continue;
        if (!strcasecmp(cmd, "EXIT") || !strcasecmp(cmd, "QUIT")) break;
        if (!strcasecmp(cmd, "HELP") || !strcmp(cmd, "?")) {
            send_str(fd, "TOPO | ROUTE <src> <dst> | LINK <a> <b> <hex> | DUMP | VER | EXIT\r\n");
        } else if (!strcasecmp(cmd, "TOPO")) {
            send_str(fd, "GW --3-- R1 --4-- R2 --5-- TGT\r\n"
                         "Nodes: GW, R1, R2, TGT | metric: uint8\r\n");
        } else if (!strcasecmp(cmd, "DUMP")) {
            isl_dump(fd, tampered);
        } else if (!strncasecmp(cmd, "ROUTE ", 6)) {
            send_str(fd, "ROUTE GW->TGT: 3 + 4 + 5 = 12 (3 hops)\r\n");
        } else if (!strncasecmp(cmd, "LINK ", 5)) {
            char a[16] = {0}, b[16] = {0}, hex[24] = {0};
            if (sscanf(cmd + 5, "%15s %15s %23s", a, b, hex) != 3) {
                send_str(fd, "LINK usage: LINK <a> <b> <hex-metric>\r\n");
                continue;
            }
            long raw = strtol(hex, NULL, 16);
            int metric = (int)(signed char)(raw & 0xFF);
            char out[160];
            snprintf(out, sizeof out,
                     "LINK %s->%s metric=%d accepted; forwarding table recomputed\r\n",
                     a, b, metric);
            send_str(fd, out);
            if (metric < 0) tampered = 1;
        } else if (!strcasecmp(cmd, "VER")) {
            send_str(fd, "rtctl 3.1 | table 64 entries | metric field 8 bit (ICD rev C)\r\n");
        } else {
            send_str(fd, "unknown command, try HELP\r\n");
        }
    }
}

int main(void) {
    signal(SIGPIPE, SIG_IGN);
    signal(SIGCHLD, SIG_IGN);

    load_identity();
    load_calibration();
    drop_privileges();

    int ls = socket(AF_INET, SOCK_STREAM, 0);
    int one = 1;
    setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons(2324);
    if (bind(ls, (struct sockaddr *)&addr, sizeof addr) < 0) {
        perror("tmtd: bind");
        return 1;
    }
    listen(ls, 16);

    for (;;) {
        int fd = accept(ls, NULL, NULL);
        if (fd < 0) continue;
        pid_t pid = fork();
        if (pid != 0) { close(fd); continue; }
        if (!strcmp(g_family, "ccsds-overflow")) serve_ccsds(fd);
        else if (!strcmp(g_family, "weak-prng")) serve_auth(fd);
        else if (!strcmp(g_family, "nav-spoof")) serve_nav(fd);
        else if (!strcmp(g_family, "isl-route")) serve_isl(fd);
        else serve_payload(fd);
        close(fd);
        _exit(0);
    }
    return 0;
}
