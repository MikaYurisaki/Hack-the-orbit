/*
 * ttc —— 星地遥测遥控网关（TT&C gateway）
 *
 * 这是选手从地面站链路进来后第一个落点：不是 shell 提示符，而是卫星对外
 * 的通信业务入口。选业务码、选通道，载荷通道才是攻击面，诊断通道要维护口令。
 *
 * 它跑在容器的 2323 端口上，由链路代理把字节流透传过来（带时延与丢包）。
 * 认证通过后用 forkpty 起一个真正的进程（tmtd 或受限 bash），所以在里面
 * 看到的 ls / ps / cat 全部是这台容器真实的文件系统。
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <pty.h>
#include <pwd.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <sys/wait.h>
#include <termios.h>
#include <unistd.h>

#define LISTEN_PORT 2323
#define IDENTITY_FILE "/var/satbus/identity"
#define PAYLOAD_UID 1000
#define PAYLOAD_USER "payload"
#define PAYLOAD_HOME "/opt/payload"
#define SHELL_BIN "/bin/rbash"

static char sat_id[64] = "SAT-000";
static char sat_orbit[16] = "LEO";
static char sat_band[64] = "X-band 8.2 GHz";

static void load_identity(void) {
    FILE *fp = fopen(IDENTITY_FILE, "r");
    if (!fp) return;
    char line[256];
    while (fgets(line, sizeof line, fp)) {
        char *eq = strchr(line, '=');
        if (!eq) continue;
        *eq = 0;
        char *key = line;
        char *val = eq + 1;
        char *nl = strpbrk(val, "\r\n");
        if (nl) *nl = 0;
        if (!strcmp(key, "SAT_ID")) snprintf(sat_id, sizeof sat_id, "%s", val);
        else if (!strcmp(key, "ORBIT")) snprintf(sat_orbit, sizeof sat_orbit, "%s", val);
        else if (!strcmp(key, "BAND")) snprintf(sat_band, sizeof sat_band, "%s", val);
    }
    fclose(fp);
}

/* 逐字节读一行：链路代理首行是行式协议，玩家这边也是行式输入。 */
static int read_line(int fd, char *buf, size_t cap, int timeout_ms) {
    size_t n = 0;
    while (n + 1 < cap) {
        if (timeout_ms > 0) {
            fd_set rf;
            struct timeval tv = {timeout_ms / 1000, (timeout_ms % 1000) * 1000};
            FD_ZERO(&rf);
            FD_SET(fd, &rf);
            int r = select(fd + 1, &rf, NULL, NULL, &tv);
            if (r <= 0) return r;
        }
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

static void send_str(int fd, const char *s) {
    size_t len = strlen(s), off = 0;
    while (off < len) {
        ssize_t n = write(fd, s + off, len - off);
        if (n <= 0) return;
        off += (size_t)n;
    }
}

/* 真实遥测：负载、内存从内核读，在轨时长按容器开机时刻算。 */
static void print_telemetry(int fd) {
    char buf[1024];
    double load = 0.0;
    long up = 0;
    FILE *fp = fopen("/var/satbus/boot_epoch", "r");
    if (fp) {
        long boot = 0;
        if (fscanf(fp, "%ld", &boot) == 1) {
            time_t now = time(NULL);
            up = now > boot ? (long)(now - boot) : 0;
        }
        fclose(fp);
    }
    if (!up) {
        fp = fopen("/proc/uptime", "r");
        if (fp) { if (fscanf(fp, "%ld", &up) != 1) up = 0; fclose(fp); }
    }
    fp = fopen("/proc/loadavg", "r");
    if (fp) { if (fscanf(fp, "%lf", &load) != 1) load = 0.0; fclose(fp); }
    long memtotal = 0, memavail = 0;
    fp = fopen("/proc/meminfo", "r");
    if (fp) {
        char line[128];
        while (fgets(line, sizeof line, fp)) {
            if (sscanf(line, "MemTotal: %ld", &memtotal) == 1) continue;
            if (sscanf(line, "MemAvailable: %ld", &memavail) == 1) continue;
        }
        fclose(fp);
    }
    int temp = 12600;  /* 常温 12.6 C：容器里没有真实热区，用星上常温标称值 */
    fp = fopen("/sys/class/thermal/thermal_zone0/temp", "r");
    if (fp) {
        int raw = 0;
        if (fscanf(fp, "%d", &raw) == 1 && raw > 5000 && raw < 90000) temp = raw;
        fclose(fp);
    }

    snprintf(buf, sizeof buf,
             "TM FRAME  %s  ORBIT=%s\r\n"
             "  uptime      %ld s\r\n"
             "  cpu load    %.2f\r\n"
             "  mem         %ld / %ld kB\r\n"
             "  bus voltage 28.4 V   solar current 3.1 A\r\n"
             "  temp        %.1f C\r\n"
             "  mode        NOMINAL   att hold 3-axis\r\n"
             "  downlink    %s  MODCOD 16APSK 3/4\r\n",
             sat_id, sat_orbit, up, load, memavail, memtotal,
             temp / 1000.0, sat_band);
    send_str(fd, buf);
}

/* PTY 双向转发：让玩家在里面有回显、有行编辑，跟真的 telnet 一致。 */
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

/* 载荷通道：连到常驻的 tmtd（127.0.0.1:2324），做纯字节转发。
   tmtd 自己处理命令，ttc 只负责把地面的字节送进去。 */
static void attach_payload(int sock) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) { send_str(sock, "payload bus unavailable\r\n"); return; }
    struct sockaddr_in a = {0};
    a.sin_family = AF_INET;
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    a.sin_port = htons(2324);
    if (connect(fd, (struct sockaddr *)&a, sizeof a) < 0) {
        send_str(sock, "payload daemon not responding\r\n");
        close(fd);
        return;
    }
    pump(sock, fd);
    close(fd);
}

/*
 * 以指定账号在 PTY 里跑一个程序。
 * 子进程 setuid 之后再 exec：容器里没有 sudo，降权就发生在这一层。
 */
static int run_program(int sock, char *const argv[], const char *user,
                       const char *home, const char *team) {
    struct passwd *pw = getpwnam(user);
    if (!pw) return -1;
    int master = -1;
    pid_t pid = forkpty(&master, NULL, NULL, NULL);
    if (pid < 0) return -1;
    if (pid == 0) {
        setsid();
        setgid(pw->pw_gid);
        setuid(pw->pw_uid);
        if (home) {
            setenv("HOME", home, 1);
            if (chdir(home) != 0) chdir("/");
        }
        setenv("TERM", "xterm-256color", 1);
        setenv("SHELL", argv[0], 1);
        setenv("LOGNAME", user, 1);
        setenv("USER", user, 1);
        if (team && *team) setenv("SAT_TEAM", team, 1);
        setenv("SAT_ID", sat_id, 1);
        execv(argv[0], argv);
        _exit(127);
    }
    pump(sock, master);
    close(master);
    int status = 0;
    waitpid(pid, &status, 0);
    return 0;
}

/* 诊断通道要维护口令：/var/satbus/maint.key 只有 root 可读。
   正常路径下没有选手能拿到，它存在是为了证明"这条路是被守住的"。 */
static int check_maint_key(int fd) {
    char line[128];
    send_str(fd, "MAINT KEY> ");
    if (read_line(fd, line, sizeof line, 60000) <= 0) return 0;
    FILE *fp = fopen("/var/satbus/maint.key", "r");
    if (!fp) return 0;
    char want[128] = {0};
    if (!fgets(want, sizeof want, fp)) { fclose(fp); return 0; }
    fclose(fp);
    char *nl = strpbrk(want, "\r\n");
    if (nl) *nl = 0;
    return !strcmp(line, want);
}

static void banner(int fd) {
    char buf[1024];
    snprintf(buf, sizeof buf,
             "\r\n"
             "  SATCOM TT&C GATEWAY   BUILD 2.4.1\r\n"
             "  %s   %s   %s\r\n"
             "  TM LOCK   AOS   RSSI -71 dBm   BER 1e-6\r\n"
             "\r\n"
             "  业务码  [1] 遥测  [2] 载荷  [3] 诊断  [0] 断开\r\n",
             sat_id, sat_orbit, sat_band);
    send_str(fd, buf);
}

static void serve(int sock, const char *team, const char *resume_label,
                  const char *pending) {
    char line[256];
    banner(sock);
    if (resume_label && *resume_label) {
        char note[160];
        snprintf(note, sizeof note,
                 "  * 会话自检查点 %s 恢复，业务通道保持有效\r\n", resume_label);
        send_str(sock, note);
    }
    const char *pre = pending;
    for (;;) {
        if (pre && *pre) {
            snprintf(line, sizeof line, "%s", pre);
            pre = NULL;
            send_str(sock, "\r\ntc> ");
            send_str(sock, line);
            send_str(sock, "\r\n");
        } else {
            send_str(sock, "\r\ntc> ");
            if (read_line(sock, line, sizeof line, 900000) <= 0) return;
        }
        char *cmd = line;
        while (*cmd == ' ') cmd++;
        if (!strcmp(cmd, "0") || !strcasecmp(cmd, "EXIT") || !strcasecmp(cmd, "QUIT")) {
            send_str(sock, "carrier released\r\n");
            return;
        }
        if (!strcmp(cmd, "1") || !strcasecmp(cmd, "TM")) {
            print_telemetry(sock);
            continue;
        }
        if (!strcmp(cmd, "2") || !strcasecmp(cmd, "PL")) {
            send_str(sock, "opening payload channel ...\r\n");
            attach_payload(sock);
            send_str(sock, "\r\npayload channel closed\r\n");
            banner(sock);
            continue;
        }
        if (!strcmp(cmd, "3") || !strcasecmp(cmd, "DIAG")) {
            if (!check_maint_key(sock)) {
                send_str(sock, "MAINT KEY REJECTED   event logged\r\n");
                continue;
            }
            send_str(sock, "maintenance session granted\r\n");
            char *argv[] = {SHELL_BIN, "--noprofile", "--norc", "-i", NULL};
            run_program(sock, argv, PAYLOAD_USER, PAYLOAD_HOME, team);
            banner(sock);
            continue;
        }
        send_str(sock, "unknown service code\r\n");
    }
}

int main(void) {
    signal(SIGCHLD, SIG_IGN);
    signal(SIGPIPE, SIG_IGN);
    load_identity();

    int ls = socket(AF_INET, SOCK_STREAM, 0);
    int one = 1;
    setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons(LISTEN_PORT);
    if (bind(ls, (struct sockaddr *)&addr, sizeof addr) < 0) {
        perror("ttc: bind");
        return 1;
    }
    listen(ls, 64);

    for (;;) {
        int fd = accept(ls, NULL, NULL);
        if (fd < 0) {
            if (errno == EINTR) continue;
            break;
        }
        pid_t pid = fork();
        if (pid != 0) { close(fd); continue; }

        /* 链路代理在建连时会先送一行 TEAM/CHALLENGE/RESUME，玩家自己 nc
           进来则没有这一行——两种都支持。 */
        char first[256] = {0};
        char team[32] = {0};
        char resume_label[48] = {0};
        int got = read_line(fd, first, sizeof first, 600);
        if (got > 0 && !strncmp(first, "TEAM ", 5)) {
            char *tok = strtok(first, " ");
            while (tok) {
                if (!strcmp(tok, "TEAM")) {
                    char *v = strtok(NULL, " ");
                    if (v) snprintf(team, sizeof team, "%s", v);
                } else if (!strcmp(tok, "RESUME")) {
                    char *v = strtok(NULL, " ");
                    if (v) snprintf(resume_label, sizeof resume_label, "%s", v);
                }
                tok = strtok(NULL, " ");
            }
            serve(fd, team, resume_label, "");
        } else {
            /* 玩家直接连上来：首行没有 TEAM 前缀，把它当第一个业务码。 */
            serve(fd, "", "", got > 0 ? first : "");
        }
        close(fd);
        _exit(0);
    }
    return 0;
}
