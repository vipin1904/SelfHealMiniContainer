#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#define CGROUP_PATH "/sys/fs/cgroup/mycontainer"

static int write_file(const char *path, const char *value) {
    int fd = open(path, O_WRONLY);
    if (fd < 0) {
        fprintf(stderr, "Failed to open %s: %s\n", path, strerror(errno));
        return -1;
    }

    size_t len = strlen(value);
    ssize_t written = write(fd, value, len);
    if (written < 0 || (size_t)written != len) {
        fprintf(stderr, "Failed to write '%s' to %s: %s\n",
                value, path, written < 0 ? strerror(errno) : "short write");
        close(fd);
        return -1;
    }

    if (close(fd) != 0) {
        fprintf(stderr, "Failed to close %s: %s\n", path, strerror(errno));
        return -1;
    }
    return 0;
}

static int setup_cgroup(pid_t pid) {
    if (mkdir(CGROUP_PATH, 0755) != 0 && errno != EEXIST) {
        fprintf(stderr, "Failed to create cgroup %s: %s\n", CGROUP_PATH, strerror(errno));
        return -1;
    }

    char path[PATH_MAX];
    char pid_buf[32];
    int ok = 1;

    // CPU limit: 50% of one core (50ms per 100ms period)
    snprintf(path, sizeof(path), "%s/cpu.max", CGROUP_PATH);
    if (write_file(path, "50000 100000\n") != 0) {
        ok = 0;
    }

    // Memory limit: 100MB
    snprintf(path, sizeof(path), "%s/memory.max", CGROUP_PATH);
    if (write_file(path, "104857600\n") != 0) {
        ok = 0;
    }

    // In cgroup v2, a process belongs to exactly one cgroup.
    // Adding it to this single group applies both CPU and memory limits.
    snprintf(path, sizeof(path), "%s/cgroup.procs", CGROUP_PATH);
    snprintf(pid_buf, sizeof(pid_buf), "%d\n", pid);
    if (write_file(path, pid_buf) != 0) {
        ok = 0;
    }

    if (ok) {
        printf("Cgroup v2 limits applied (%s): CPU=50%%, Memory=100MB\n", CGROUP_PATH);
        return 0;
    }
    fprintf(stderr, "Warning: one or more cgroup v2 limits failed to apply.\n");
    return -1;
}

int main(int argc, char *argv[]) {
    const char *cmd = "/bin/sh";
    const char *rootfs_arg = getenv("ROOTFS");
    if (!rootfs_arg || rootfs_arg[0] == '\0') {
        rootfs_arg = "./rootfs";
    }

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--cmd") == 0 && i + 1 < argc) {
            cmd = argv[++i];
        } else if (strcmp(argv[i], "--rootfs") == 0 && i + 1 < argc) {
            rootfs_arg = argv[++i];
        } else if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
            printf("Usage: %s [--rootfs <path>] [--cmd <command>]\n", argv[0]);
            return 0;
        }
    }

    char rootfs[PATH_MAX];
    if (!realpath(rootfs_arg, rootfs)) {
        fprintf(stderr, "Rootfs path not found: %s (%s)\n", rootfs_arg, strerror(errno));
        fprintf(stderr, "Run ./setup_rootfs.sh first or pass --rootfs <path>.\n");
        return 1;
    }

    printf("Starting container (rootfs=%s)...\n", rootfs);

    if (unshare(CLONE_NEWPID | CLONE_NEWUTS | CLONE_NEWNS | CLONE_NEWNET) == -1) {
        perror("unshare");
        return 1;
    }

    pid_t pid = fork();
    if (pid < 0) {
        perror("fork");
        return 1;
    }

    if (pid == 0) {
        if (sethostname("mini-container", strlen("mini-container")) != 0) {
            perror("sethostname");
        }
        printf("Inside container: PID=%d\n", getpid());

        if (mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL) == -1) {
            perror("mount MS_PRIVATE");
            exit(1);
        }

        if (mount(rootfs, rootfs, "bind", MS_BIND | MS_REC, NULL) == -1) {
            perror("mount bind rootfs");
            exit(1);
        }

        if (chdir(rootfs) != 0) {
            perror("chdir rootfs");
            exit(1);
        }

        if (chroot(".") != 0) {
            perror("chroot");
            exit(1);
        }

        if (chdir("/") != 0) {
            perror("chdir /");
            exit(1);
        }

        char *argv_exec[] = {"/bin/sh", "-c", (char *)cmd, NULL};
        execve("/bin/sh", argv_exec, NULL);
        perror("execve");
        exit(1);
    }

    // Parent process (host)
    setup_cgroup(pid);

    int status = 0;
    if (waitpid(pid, &status, 0) < 0) {
        perror("waitpid");
    }

    if (rmdir(CGROUP_PATH) != 0 && errno != ENOENT) {
        fprintf(stderr, "Failed to remove cgroup %s: %s\n", CGROUP_PATH, strerror(errno));
    }

    printf("Container exited.\n");
    return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
