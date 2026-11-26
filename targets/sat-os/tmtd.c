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
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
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
#include <sys/wait.h>
#include <unistd.h>

#define PAYLOAD_HOME "/opt/payload"
#define DATA_DIR PAYLOAD_HOME "/data"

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

int main(void) {
    signal(SIGPIPE, SIG_IGN);
    signal(SIGCHLD, SIG_IGN);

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
        close(fd);
        _exit(0);
    }
    return 0;
}
