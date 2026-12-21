#pragma once

#include <algorithm>
#include <cerrno>
#include <cstdlib>
#include <fcntl.h>
#include <fcitx-utils/event.h>
#include <fcitx-utils/unixfd.h>
#include <signal.h>
#include <spawn.h>
#include <string>
#include <string_view>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>
#include <vector>

namespace localvoice {

// One process per utterance or edit batch. All IPC and cleanup run on Fcitx's event loop.
// No thread, open microphone, or polling timer remains between utterances.
class Worker {
public:
    explicit Worker(fcitx::EventLoop &loop) : loop_(loop) {}

    ~Worker() {
        if (pid_ > 0) {
            sendLine("cancel");
            terminate(pid_);
        }
        for (auto &p : retiring_) {
            terminate(p.pid);
        }
    }

    enum class Job { Dictate, Learn };

    bool start(Job job = Job::Dictate) {
        std::string path;
        if (const char *root = std::getenv("GBOARD_VOICE_HOME"); root && *root) {
            path = root;
        } else if (const char *home = std::getenv("HOME"); home && *home) {
            path = std::string(home) + "/.local/share/gboard-local-voice";
        }
        if (path.empty() || path.front() != '/' || pid_ > 0) {
            return false;
        }
        path += job == Job::Learn ? "/bin/voice-learn" : "/bin/voice-worker";

        // Advertise the extended protocol only to our worker. Older modules
        // can still use an updated worker while Fcitx awaits its next reload.
        char levels[] = "GBOARD_VOICE_LEVELS=1";
        char retry[] = "GBOARD_VOICE_RETRY=1";
        std::vector<char *> env{levels, retry};
        for (char **entry = environ; *entry; ++entry) {
            std::string_view name(*entry);
            if (name.find("GBOARD_VOICE_LEVELS=") != 0 && name.find("GBOARD_VOICE_RETRY=") != 0) {
                env.push_back(*entry);
            }
        }
        env.push_back(nullptr);

        int pair[2];
        if (::socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, pair) < 0) {
            return false;
        }
        auto parent = fcitx::UnixFD::own(pair[0]);
        auto child = fcitx::UnixFD::own(pair[1]);
        posix_spawn_file_actions_t actions;
        if (posix_spawn_file_actions_init(&actions)) {
            return false;
        }
        posix_spawnattr_t attrs;
        if (posix_spawnattr_init(&attrs)) {
            posix_spawn_file_actions_destroy(&actions);
            return false;
        }
        char *args[] = {path.data(), nullptr};
        pid_t childPid;
        // Group id 0 creates a new group led by this exact child. Helpers
        // such as pw-record inherit it, separate from the desktop's Fcitx.
        const bool ok =
            !posix_spawnattr_setflags(&attrs, POSIX_SPAWN_SETPGROUP) &&
            !posix_spawnattr_setpgroup(&attrs, 0) &&
            !posix_spawn_file_actions_adddup2(&actions, child.fd(), STDIN_FILENO) &&
            (job == Job::Learn
                 ? !posix_spawn_file_actions_addopen(&actions, STDOUT_FILENO, "/dev/null",
                                                    O_WRONLY, 0) &&
                       !posix_spawn_file_actions_adddup2(&actions, STDOUT_FILENO, STDERR_FILENO)
                 : !posix_spawn_file_actions_adddup2(&actions, child.fd(), STDOUT_FILENO))
#if defined(__GLIBC__) && __GLIBC_PREREQ(2, 34)
            && !posix_spawn_file_actions_addclosefrom_np(&actions, 3)
#endif
            && !posix_spawn(&childPid, path.c_str(), &actions, &attrs, args, env.data());
        posix_spawnattr_destroy(&attrs);
        posix_spawn_file_actions_destroy(&actions);
        if (!ok) {
            return false;
        }
        pid_ = childPid;
        socket_ = std::move(parent);
        return true;
    }

    int fd() const { return socket_.fd(); }

    bool sendLine(const std::string &line) const {
        if (!socket_.isValid()) {
            return false;
        }
        const std::string data = line + '\n';
        ssize_t n;
        do {
            n = ::send(fd(), data.data(), data.size(), MSG_DONTWAIT | MSG_NOSIGNAL);
        } while (n < 0 && errno == EINTR);
        return n == static_cast<ssize_t>(data.size());
    }

    void finish(const std::string &line) {
        if (pid_ <= 0) {
            return;
        }
        sendLine(line);
        socket_.reset();
        // Permit short writes of the learning snapshot. Never wait synchronously.
        const uint64_t grace = line == "cancel" ? 750000 : 5000000;
        retiring_.push_back({pid_, fcitx::now(CLOCK_MONOTONIC) + grace});
        pid_ = -1;
        if (!reaper_) {
            reaper_ = loop_.addTimeEvent(
                CLOCK_MONOTONIC, 0, 10000, [this](fcitx::EventSourceTime *timer, uint64_t) {
                    auto done = [](const Child &p) {
                        return reap(p.pid, fcitx::now(CLOCK_MONOTONIC) >= p.deadline);
                    };
                    retiring_.erase(std::remove_if(retiring_.begin(), retiring_.end(), done),
                                    retiring_.end());
                    if (!retiring_.empty()) {
                        timer->setNextInterval(100000);
                        timer->setOneShot();
                    }
                    return true;
                });
        }
        reaper_->setNextInterval(50000);
        reaper_->setOneShot();
    }

private:
    static bool reap(pid_t pid, bool expired, bool shutdown = false) {
        // WNOWAIT keeps the leader's pid reserved until any remaining helpers
        // are stopped. Never signal a group if the child has already been
        // reaped elsewhere or no longer leads the private process group.
        siginfo_t status{};
        int rc;
        do {
            rc = ::waitid(P_PID, pid, &status, WEXITED | WNOHANG | WNOWAIT);
        } while (rc < 0 && errno == EINTR);
        if (rc < 0) {
            return errno == ECHILD;
        }
        if (!status.si_pid && !expired) {
            return false;
        }
        if (pid > 1 && ::getpgid(pid) == pid && ::getpgrp() != pid) {
            ::kill(-pid, SIGKILL);
        } else if (!status.si_pid) {
            ::kill(pid, SIGKILL);
        }
        pid_t result;
        do {
            result = ::waitpid(pid, nullptr, shutdown ? 0 : WNOHANG);
        } while (result < 0 && errno == EINTR);
        return result == pid || (result < 0 && errno == ECHILD);
    }

    // Only used on Fcitx shutdown.
    static void terminate(pid_t pid) { reap(pid, true, true); }

    struct Child {
        pid_t pid;
        uint64_t deadline;
    };
    fcitx::EventLoop &loop_;
    fcitx::UnixFD socket_;
    pid_t pid_ = -1;
    std::vector<Child> retiring_;
    std::unique_ptr<fcitx::EventSourceTime> reaper_;
};

} // namespace localvoice
