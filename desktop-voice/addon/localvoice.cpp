#include "edit_tracker.h"

#include <fcitx-config/iniparser.h>
#include <fcitx-utils/utf8.h>
#include <fcitx/addonfactory.h>
#include <fcitx/addonmanager.h>
#include <fcitx/inputcontext.h>
#include <fcitx/inputpanel.h>
#include <fcitx/instance.h>
#include <functional>
#include <iterator>
#include <optional>
#include <sstream>

namespace localvoice {
using namespace fcitx;

constexpr size_t previewWidth = 38;
constexpr size_t shortFrameBytes = 65536;
constexpr size_t resultFrameBytes = 8 * 1024 * 1024;
constexpr char configPath[] = "conf/localvoice.conf";
FCITX_CONFIGURATION_CLASS(VoiceConfig,
                          KeyListOption trigger{this,
                                                "TriggerKey",
                                                "点按或按住说话",
                                                {Key(FcitxKey_V, KeyState::Super)},
                                                KeyListConstrain()};
                          Option<int, IntConstrain> preview{this, "PreviewMs",
                                                            "有建议时预览毫秒数", 450,
                                                            IntConstrain(50, 5000)};
                          Option<int, IntConstrain> plain{this, "PlainMs", "无改动时预览毫秒数",
                                                          150, IntConstrain(50, 5000)};
                          Option<bool> learnEdits{this, "LearnEdits", "学习语音上屏后的改词",
                                                  true};)

class Choice : public CandidateWord {
public:
    using Select = std::function<void(InputContext *)>;
    Choice(std::string text, Select select)
        : CandidateWord(Text(std::move(text))), select_(std::move(select)) {}
    void select(InputContext *ic) const override {
        // Committing the choice releases the panel's candidate list.
        auto select = select_;
        select(ic);
    }

private:
    Select select_;
};

// Keep the caret-side panel narrow. For corrections center the preview on
// the first difference. The actual commit always uses the full worker string.
static std::string excerpt(const std::string &text, const std::string &base = {}) {
    constexpr size_t width = previewWidth;
    const size_t length = utf8::length(text);
    if (length <= width) {
        return text;
    }
    size_t start = length - width;
    if (!base.empty() && base != text) {
        size_t prefix = 0;
        while (prefix < text.size() && prefix < base.size() && text[prefix] == base[prefix]) {
            ++prefix;
        }
        while (prefix && prefix < text.size() && (text[prefix] & 0xc0) == 0x80) {
            --prefix;
        }
        size_t n = utf8::length(text, 0, prefix);
        start = std::min(start, n > 12 ? n - 12 : 0);
    }
    auto first = utf8::nextNChar(text.begin(), start);
    auto last = utf8::nextNChar(first, width);
    return (start ? "…" : "") + std::string(first, last) + (last == text.end() ? "" : "…");
}

// Bound alignment work to the visible excerpt, independent of utterance length.
// Repeated unchanged spans between edits keep their normal formatting.
static Text highlightedPreview(const std::string &value, const std::string &original) {
    if (value == original) {
        return Text(excerpt(value), TextFormatFlag::DontCommit);
    }
    auto characters = [](const std::string &s) {
        std::vector<std::string> out;
        for (auto it = s.begin(); it != s.end();) {
            auto next = utf8::nextChar(it);
            out.emplace_back(it, next);
            it = next;
        }
        return out;
    };
    auto a = characters(excerpt(value, original));
    auto b = characters(excerpt(original, value));
    // Longest common subsequence of code points, plus two possible ellipses.
    unsigned char common[previewWidth + 3][previewWidth + 3] = {};
    for (size_t i = 1; i <= a.size(); ++i) {
        for (size_t j = 1; j <= b.size(); ++j) {
            common[i][j] = a[i - 1] == b[j - 1] ? common[i - 1][j - 1] + 1
                                                : std::max(common[i - 1][j], common[i][j - 1]);
        }
    }
    std::vector<bool> edited(a.size(), true);
    for (size_t i = a.size(), j = b.size(); i && j;) {
        if (a[i - 1] == b[j - 1]) {
            edited[--i] = false;
            --j;
        } else if (common[i - 1][j] > common[i][j - 1]) {
            --i;
        } else {
            --j;
        }
    }
    Text text;
    for (size_t i = 0; i < a.size(); ++i) {
        TextFormatFlags flags = TextFormatFlag::DontCommit;
        if (edited[i] && a[i] != "…") {
            flags |= TextFormatFlag::HighLight;
            flags |= TextFormatFlag::Underline;
        }
        text.append(a[i], flags);
    }
    return text.normalize();
}

class LocalVoice final : public AddonInstance, public TrackableObject<LocalVoice> {
    enum class Phase { Idle, Starting, RetryWait, Recording, Processing, Preview, Error };
    static constexpr int retryDelaysMs[] = {250, 600};
    static constexpr int startupTimeoutMs = 3000;
    struct Session {
        Phase phase = Phase::Idle;
        size_t retries = 0;
        TrackableObjectReference<InputContext> target;
        std::string im;
        std::optional<std::pair<unsigned, unsigned>> cursor;
        std::optional<Rect> rect;
        std::string buffer, original, corrected, partial, backend, decoderRetry;
        uint64_t started = 0;
        int level = -1;
        bool repeated = false;
        bool tapped = false;
        bool handsFree = false;
        bool confirmOnly = false;
        std::vector<std::string> suggestions, terms;
        bool paused = false;

        bool canStop() const {
            return phase == Phase::Starting || phase == Phase::RetryWait ||
                   phase == Phase::Recording;
        }
    };

public:
    explicit LocalVoice(Instance *instance)
        : instance_(instance), worker_(instance->eventLoop()), edits_(*instance) {
        reloadConfig();
        timer_ = instance_->eventLoop().addTimeEvent(CLOCK_MONOTONIC, 0, 1000,
                                                     [this](EventSourceTime *, uint64_t) {
                                                         onTimeout();
                                                         return true;
                                                     });
        timer_->setEnabled(false);
        releaseTimer_ = instance_->eventLoop().addTimeEvent(
            CLOCK_MONOTONIC, 0, 1000, [this](EventSourceTime *, uint64_t) {
                const bool stopKey = holdingStop_;
                clearHeld();
                if (!stopKey && session_.canStop()) {
                    if (session_.tapped && !session_.repeated) {
                        handsFree();
                    } else {
                        stop();
                    }
                }
                return true;
            });
        releaseTimer_->setEnabled(false);
        handlers_.push_back(instance_->watchEvent(
            EventType::InputContextKeyEvent, EventWatcherPhase::PreInputMethod,
            [this](Event &event) { onKey(static_cast<KeyEvent &>(event)); }));
        for (auto type : {EventType::InputContextFocusOut, EventType::InputContextFocusIn,
                          EventType::InputContextReset, EventType::InputContextDestroyed,
                          EventType::InputContextSwitchInputMethod,
                          EventType::InputContextInputMethodDeactivated,
                          EventType::InputContextSurroundingTextUpdated,
                          EventType::InputContextCursorRectChanged,
                          EventType::InputContextCapabilityAboutToChange}) {
            handlers_.push_back(instance_->watchEvent(
                type, EventWatcherPhase::PreInputMethod,
                [this](Event &event) { onContext(static_cast<InputContextEvent &>(event)); }));
        }
    }

    void reloadConfig() override {
        edits_.clear();
        readAsIni(config_, configPath);
    }
    const Configuration *getConfig() const override { return &config_; }
    void setConfig(const RawConfig &cfg) override {
        edits_.clear();
        config_.load(cfg, true);
        safeSaveAsIni(config_, configPath);
    }

private:
    void afterMs(int ms) {
        timer_->setNextInterval(uint64_t(ms) * 1000);
        timer_->setOneShot();
    }

    bool validTarget() const {
        auto *ic = session_.target.get();
        if (!ic || !ic->hasFocus() || blocked(ic->capabilityFlags()) ||
            instance_->inputMethod(ic) != session_.im ||
            (session_.rect && ic->cursorRect() != *session_.rect)) {
            return false;
        }
        const auto &surrounding = ic->surroundingText();
        return !session_.cursor ||
               (surrounding.isValid() &&
                *session_.cursor == std::make_pair(surrounding.cursor(), surrounding.anchor()));
    }

    void clearHeld() {
        releaseTimer_->setEnabled(false);
        held_.unwatch();
        holdingStop_ = false;
    }

    void onContext(InputContextEvent &event) {
        edits_.onContext(event);
        const auto type = event.type();
        if ((type == EventType::InputContextFocusIn && finalKeyTarget_.get() != event.inputContext()) ||
            ((type == EventType::InputContextFocusOut || type == EventType::InputContextDestroyed) &&
             finalKeyTarget_.get() == event.inputContext())) {
            finalKeyTarget_.unwatch();
        }
        if (holdingStop_ &&
            ((type == EventType::InputContextFocusIn && held_.get() != event.inputContext()) ||
             ((type == EventType::InputContextFocusOut ||
               type == EventType::InputContextDestroyed) &&
              held_.get() == event.inputContext()))) {
            clearHeld();
        }
        if (session_.phase == Phase::Idle) {
            return;
        }
        if (type == EventType::InputContextFocusIn) {
            if (session_.target.get() != event.inputContext()) {
                finish();
            }
            return;
        }
        if (event.inputContext() != session_.target.get()) {
            return;
        }
        if (type == EventType::InputContextCapabilityAboutToChange &&
            !blocked(static_cast<CapabilityEvent &>(event).newFlags())) {
            return;
        }
        if ((type == EventType::InputContextSurroundingTextUpdated ||
             type == EventType::InputContextCursorRectChanged) &&
            validTarget()) {
            return;
        }
        finish("cancel", type != EventType::InputContextDestroyed);
    }

    void onKey(KeyEvent &event) {
        auto *ic = event.inputContext();
        const auto key = event.key();
        const bool repeat = event.rawKey().states().test(KeyState::Repeat);
        const auto raw = event.origKey();
        const bool enter = key.sym() == FcitxKey_Return || key.sym() == FcitxKey_KP_Enter;
        // Never forward a voice confirmation's key-up or auto-repeat to the app,
        // including when the preview timer has already committed the text.
        if (finalKeyTarget_.get() == ic) {
            if (enter && (event.isRelease() || repeat ||
                          now(CLOCK_MONOTONIC) - finalKeyTime_ < (finalKeyDown_ ? 2000000 : 55000))) {
                finalKeyTime_ = now(CLOCK_MONOTONIC);
                finalKeyDown_ = !event.isRelease();
                event.filterAndAccept();
                return;
            }
            if (!event.isRelease() && !key.isModifier()) {
                finalKeyTarget_.unwatch();
            }
        }
        const bool trigger =
            std::any_of(config_.trigger->begin(), config_.trigger->end(),
                        [&](const Key &shortcut) { return key.check(shortcut.normalize()); });
        // Some frontends synthesize repeated key-up / key-down pairs with
        // neither event marked as Repeat. A matching press within 55ms keeps
        // the same recording alive, even if the modifier was released first.
        const bool sameKey = (raw.code() && heldKey_.code()) ? raw.code() == heldKey_.code()
                                                             : raw.sym() == heldKey_.sym();
        if (held_.get() == ic && sameKey) {
            event.filterAndAccept();
            if (!event.isRelease()) {
                releaseTimer_->setEnabled(false);
                if (!holdingStop_) {
                    session_.repeated = true;
                }
            } else if (!repeat) {
                // Measure the key hold before the debounce interval starts.
                if (!holdingStop_) {
                    session_.tapped = now(CLOCK_MONOTONIC) - session_.started < 400000;
                }
                releaseTimer_->setNextInterval(55000);
                releaseTimer_->setOneShot();
            }
            return;
        }
        if (event.isRelease() || key.isModifier()) {
            // Rime refreshes its UI even on key-up. Do not let the releases
            // of Tab or modifiers erase our hints and clickable choices.
            if (session_.target.get() == ic) {
                if (event.isRelease() && key.check(FcitxKey_Tab) && session_.paused) {
                    event.filterAndAccept();
                } else {
                    event.filter();
                }
            }
            return;
        }
        if (session_.phase != Phase::Idle && (session_.target.get() != ic || !validTarget())) {
            finish();
        }
        if (trigger) {
            if (repeat || !ic->hasFocus() || blocked(ic->capabilityFlags())) {
                return;
            }
            if (session_.handsFree && session_.phase != Phase::Error) {
                // The second press only ends this turn. Keep swallowing its
                // repeats even if the worker finishes before the key goes up.
                event.filterAndAccept();
                if (session_.canStop()) {
                    stop();
                }
                held_ = ic->watch();
                heldKey_ = raw;
                holdingStop_ = true;
                return;
            }
            if (session_.phase != Phase::Idle) {
                finish();
            }
            clearHeld();
            // A composition (including client-only preedit) belongs to the IM.
            if (instance_->isComposing(ic) || !ic->inputPanel().preedit().empty() ||
                !ic->inputPanel().clientPreedit().empty() ||
                (ic->inputPanel().candidateList() &&
                 !ic->inputPanel().candidateList()->empty())) {
                return;
            }
            event.filterAndAccept();
            held_ = ic->watch();
            heldKey_ = raw;
            begin(ic);
            return;
        }
        if (session_.phase == Phase::Idle) {
            if (enter && !repeat) {
                edits_.beforeEnter(ic);
            }
            return;
        }
        if (key.sym() == FcitxKey_Escape) {
            event.filterAndAccept();
            finish();
        } else if (key.check(FcitxKey_Tab) && session_.phase != Phase::Error) {
            event.filterAndAccept();
            session_.paused = true;
            if (session_.phase == Phase::Preview) {
                showPreview();
            }
        } else if (enter) {
            finalKeyTarget_ = ic->watch();
            finalKeyTime_ = now(CLOCK_MONOTONIC);
            finalKeyDown_ = true;
            event.filterAndAccept();
            if (session_.phase == Phase::Preview) {
                choose(-1);
            } else if (session_.canStop()) {
                stop();
            } else if (session_.phase == Phase::Error) {
                finish();
            }
        } else if (session_.phase == Phase::Preview && !session_.confirmOnly && key.isDigit() &&
                   size_t(key.digit()) <= session_.terms.size() + session_.suggestions.size()) {
            event.filterAndAccept();
            choose(key.digit());
        } else {
            // Pass ordinary typing and cursor movement straight through after
            // invalidating this request. A late result must never follow it.
            finish();
        }
    }

    void begin(InputContext *ic) {
        edits_.clear();
        ++generation_;
        session_.started = now(CLOCK_MONOTONIC);
        session_.target = ic->watch();
        session_.im = instance_->inputMethod(ic);
        const auto &surrounding = ic->surroundingText();
        if (surrounding.isValid()) {
            session_.cursor = std::make_pair(surrounding.cursor(), surrounding.anchor());
        }
        if (ic->cursorRect().height() > 0) {
            session_.rect = ic->cursorRect();
        }
        startWorker();
    }

    void startWorker() {
        session_.phase = Phase::Starting;
        if (!worker_.start()) {
            workerFailure("无法启动本地语音，请检查安装");
            return;
        }
        if (session_.handsFree && !worker_.sendLine("tap")) {
            workerFailure("本地语音已断开");
            return;
        }
        io_ = instance_->eventLoop().addIOEvent(
            worker_.fd(), {IOEventFlag::In, IOEventFlag::Err, IOEventFlag::Hup},
            [this](EventSourceIO *, int fd, IOEventFlags flags) {
                readWorker(fd, flags);
                return true;
            });
        afterMs(startupTimeoutMs);
        status("正在启动麦克风  ·  Esc 取消");
    }

    void workerFailure(const std::string &message, bool timedOut = false) {
        if (session_.phase != Phase::Starting || session_.retries >= std::size(retryDelaysMs)) {
            error(message);
            return;
        }
        io_.reset();
        worker_.finish("cancel");
        // Keep the target, original key timing and tap/Tab decisions. An
        // incomplete frame belongs exclusively to the discarded socket.
        session_.buffer.clear();
        session_.phase = Phase::RetryWait;
        const int delay = retryDelaysMs[session_.retries++];
        // A wedged worker may need the reaper's full 750 ms cancellation grace.
        afterMs(timedOut ? 1000 : delay);
        status("语音启动失败，正在重试 " + std::to_string(session_.retries) + "/" +
                   std::to_string(std::size(retryDelaysMs)),
               {}, "Esc 取消");
    }

    void handsFree() {
        if (!validTarget()) {
            finish();
            return;
        }
        session_.handsFree = true;
        if (session_.phase == Phase::RetryWait) {
            return;
        }
        if (!worker_.sendLine("tap")) {
            workerFailure("本地语音已断开");
        } else if (session_.phase == Phase::Recording) {
            showListening();
        }
    }

    void stop() {
        if (!validTarget() || session_.phase == Phase::RetryWait) {
            finish();
        } else if (!worker_.sendLine("stop")) {
            error("本地语音已断开");
        } else {
            session_.phase = Phase::Processing;
            showListening();
            afterMs(45000);
        }
    }

    void readWorker(int fd, IOEventFlags flags) {
        if (!validTarget()) {
            finish();
            return;
        }
        // Bound time spent in this callback, including malformed streams.
        char chunk[8192];
        for (int i = 0; i < 8 && io_; ++i) {
            const ssize_t n = ::recv(fd, chunk, sizeof(chunk), MSG_DONTWAIT);
            if (n < 0 && errno == EINTR) {
                continue;
            }
            if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK) &&
                !flags.test(IOEventFlag::Hup) && !flags.test(IOEventFlag::Err)) {
                return;
            }
            if (n <= 0) {
                workerFailure("本地语音已断开");
                return;
            }
            // Search only the new block. A long final result can span many
            // callbacks, and rescanning the accumulated prefix would be quadratic.
            const char *pos = chunk;
            const char *limit = chunk + n;
            while (pos != limit) {
                const auto end = std::find(pos, limit, '\n');
                session_.buffer.append(pos, end);
                const auto &buffer = session_.buffer;
                if (buffer.size() > resultFrameBytes ||
                    (buffer.size() > shortFrameBytes && buffer.compare(0, 6, "final\t") &&
                     buffer.compare(0, 8, "confirm\t"))) {
                    error("语音结果过长");
                    return;
                }
                if (end == limit) {
                    break;
                }
                pos = end + 1;
                std::string line;
                line.swap(session_.buffer);
                if (line.empty() || !utf8::validate(line) || !onLine(line)) {
                    error("语音结果格式不正确");
                    return;
                }
                if (!io_) {
                    return;
                }
            }
        }
    }

    bool onLine(const std::string &line) {
        if (line.back() == '\t' || session_.phase == Phase::Preview) {
            return false;
        }
        std::istringstream fields(line);
        std::vector<std::string> f;
        for (std::string field; std::getline(fields, field, '\t');) {
            if (field.empty() || f.size() >= 8 ||
                std::any_of(field.begin(), field.end(),
                            [](unsigned char c) { return c < 32 || c == 127; })) {
                return false;
            }
            f.push_back(std::move(field));
        }
        if (f.size() == 2 && f[0] == "error") {
            workerFailure(excerpt(f[1]));
            return true;
        }
        // The microphone reports a level even for digital silence. Workers
        // without meters may instead send a partial or a result first.
        if (session_.phase == Phase::Starting) {
            timer_->setEnabled(false);
            session_.phase = Phase::Recording;
        }
        if (f.size() == 2 && f[0] == "level" && f[1].size() == 1 && f[1][0] >= '0' &&
            f[1][0] <= '5') {
            const int level = f[1][0] - '0';
            if (session_.phase == Phase::Recording && session_.level != level) {
                session_.level = level;
                showListening();
            }
        } else if (f.size() == 2 && f[0] == "retry" && (f[1] == "1/2" || f[1] == "2/2")) {
            // Replay is internal to the decoder. Keep the same worker, key
            // state, and post-stop deadline, and discard its stale preview.
            session_.partial.clear();
            session_.decoderRetry = "正在重试识别 " + f[1];
            showListening();
        } else if (f.size() == 2 && f[0] == "backend") {
            if (f[1] == "ok") {
                session_.backend = "CPU + NPU  ";
            } else if (f[1] == "timeout") {
                session_.backend = "CPU · NPU 超时  ";
            } else {
                session_.backend = "CPU  ";
            }
        } else if (f.size() == 2 && (f[0] == "partial" || f[0] == "segment")) {
            session_.decoderRetry.clear();
            session_.partial = excerpt(f[1]);
            showListening();
        } else if (f.size() == 2 && f[0] == "confirm" && session_.terms.empty()) {
            session_.corrected = f[1];
            session_.confirmOnly = true;
            session_.paused = true;
            session_.phase = Phase::Preview;
            showPreview();
        } else if (f.size() == 2 && f[0] == "term" && session_.terms.size() < 3) {
            session_.terms.push_back(f[1]);
        } else if (f.size() >= 3 && f[0] == "final" && f.size() + session_.terms.size() <= 8) {
            session_.original = f[1];
            session_.corrected = f[2];
            session_.suggestions.assign(f.begin() + 3, f.end());
            session_.phase = Phase::Preview;
            showPreview();
        } else {
            return false;
        }
        return true;
    }

    void status(const std::string &label, const std::string &text = {},
                const std::string &hint = {}) {
        auto *ic = session_.target.get();
        auto &panel = ic->inputPanel();
        panel.reset();
        panel.setAuxUp(Text(label));
        if (!hint.empty()) {
            panel.setAuxDown(Text(hint));
        }
        if (!text.empty()) {
            panel.setPreedit(Text(text, TextFormatFlag::DontCommit));
        }
        ic->updateUserInterface(UserInterfaceComponent::InputPanel);
    }

    void showListening() {
        if (session_.phase == Phase::Processing) {
            status(session_.decoderRetry.empty() ? "正在识别  " : session_.decoderRetry,
                   session_.partial, "Esc 取消");
            return;
        }
        static const char *const meter[] = {"声音很小", "▮····", "▮▮···",
                                            "▮▮▮··",    "▮▮▮▮·", "▮▮▮▮▮"};
        std::string label = "正在听  ";
        if (session_.level >= 0) {
            label += meter[session_.level];
            label += "  ";
        }
        label += session_.decoderRetry;
        if (session_.handsFree) {
            status(label, session_.partial, "Enter 或再按快捷键结束  ·  Esc 取消");
        } else {
            status(label, session_.partial, "松开或 Enter 结束  ·  Esc 取消");
        }
    }

    void showPreview() {
        auto *ic = session_.target.get();
        auto &panel = ic->inputPanel();
        // Clear the post-stop watchdog or auto-commit timer. A paused
        // preview waits for a user decision while its target remains valid.
        timer_->setEnabled(false);
        panel.reset();
        if (session_.confirmOnly) {
            // A secondary model alone may hallucinate on noise. Never submit
            // this result on a timeout, mouse click, or number key.
            panel.setAuxUp(Text(session_.backend + "备选，请确认  "));
            panel.setPreedit(Text(excerpt(session_.corrected), TextFormatFlag::DontCommit));
            panel.setAuxDown(Text("Enter 确认  ·  Esc 取消"));
            ic->updateUserInterface(UserInterfaceComponent::InputPanel);
            return;
        }
        const bool changed = session_.corrected != session_.original;
        const bool options =
            changed || !session_.suggestions.empty() || !session_.terms.empty();
        panel.setAuxUp(Text(session_.backend + (changed ? "已校正  " : "听写  ")));
        panel.setPreedit(highlightedPreview(session_.corrected, session_.original));
        if (!session_.paused) {
            panel.setAuxDown(Text("Tab 暂停选词  ·  0 原文  ·  Esc 取消"));
            afterMs(options ? *config_.preview : *config_.plain);
        } else {
            auto list = std::make_unique<CommonCandidateList>();
            list->setLayoutHint(CandidateLayoutHint::Vertical);
            list->setPageSize(6);
            list->setLabels({"0. ", "1. ", "2. ", "3. ", "4. ", "5. "});
            auto append = [&](const std::string &label) {
                list->append<Choice>(label, [self = watch(), id = generation_,
                                             index = list->totalSize()](InputContext *target) {
                    auto *voice = self.get();
                    if (voice && voice->generation_ == id &&
                        voice->session_.target.get() == target) {
                        voice->choose(index);
                    }
                });
            };
            append("原文  " + excerpt(session_.original, session_.corrected));
            for (const auto &proposal : session_.suggestions) {
                append(excerpt(proposal, session_.corrected));
            }
            for (const auto &term : session_.terms) {
                append("记住  " + excerpt(term));
            }
            panel.setCandidateList(std::move(list));
            panel.setAuxDown(Text("Enter 确认  ·  Esc 取消"));
        }
        ic->updateUserInterface(UserInterfaceComponent::InputPanel);
    }

    void choose(int index) {
        if (session_.phase != Phase::Preview || !validTarget()) {
            finish();
            return;
        }
        auto *ic = session_.target.get();
        auto text = session_.corrected;
        std::string command = "accept\t0";
        if (index == 0) {
            command = "original";
            text = session_.original;
        } else if (index > 0 && size_t(index) <= session_.suggestions.size()) {
            text = session_.suggestions[index - 1];
            command = "accept\t" + std::to_string(index);
        } else if (index > 0) {
            command = "learn\t" + std::to_string(size_t(index) - session_.suggestions.size());
        }
        finish(command);
        if (*config_.learnEdits) {
            edits_.arm(ic, text);
        }
        ic->commitString(text);
    }

    void error(const std::string &message) {
        io_.reset();
        worker_.finish("cancel");
        session_.phase = Phase::Error;
        status(message);
        afterMs(2100);
    }

    void finish(const std::string &command = "cancel", bool clear = true) {
        auto *ic = session_.target.get();
        timer_->setEnabled(false);
        io_.reset();
        worker_.finish(command);
        if (!holdingStop_ || command == "cancel") {
            clearHeld();
        }
        session_ = {};
        if (ic && clear) {
            ic->inputPanel().reset();
            ic->updateUserInterface(UserInterfaceComponent::InputPanel);
        }
    }

    void onTimeout() {
        if (!validTarget()) {
            finish();
        } else if (session_.phase == Phase::Starting) {
            workerFailure("麦克风启动超时，请检查音频输入", true);
        } else if (session_.phase == Phase::RetryWait) {
            // Resolve a pending key-up before reopening the microphone.
            if (releaseTimer_->isEnabled()) {
                afterMs(60);
            } else {
                startWorker();
            }
        } else if (session_.phase == Phase::Processing) {
            error("语音识别超时");
        } else if (session_.phase == Phase::Preview && !session_.paused &&
                   !session_.confirmOnly) {
            choose(-1);
        } else if (session_.phase == Phase::Error) {
            finish();
        }
    }

    Instance *instance_;
    VoiceConfig config_;
    Worker worker_;
    EditTracker edits_;
    Session session_;
    uint64_t generation_ = 0;
    Key heldKey_;
    bool holdingStop_ = false;
    TrackableObjectReference<InputContext> held_;
    TrackableObjectReference<InputContext> finalKeyTarget_;
    uint64_t finalKeyTime_ = 0;
    bool finalKeyDown_ = false;
    std::vector<std::unique_ptr<HandlerTableEntry<EventHandler>>> handlers_;
    std::unique_ptr<EventSourceTime> timer_, releaseTimer_;
    std::unique_ptr<EventSourceIO> io_;
};

class Factory final : public AddonFactory {
    AddonInstance *create(AddonManager *manager) override {
        return new LocalVoice(manager->instance());
    }
};
} // namespace localvoice

FCITX_ADDON_FACTORY(localvoice::Factory)
