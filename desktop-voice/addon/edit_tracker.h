#pragma once

#include "worker.h"

#include <fcitx-utils/utf8.h>
#include <fcitx/inputcontext.h>
#include <fcitx/inputpanel.h>
#include <fcitx/instance.h>
#include <functional>
#include <optional>

namespace localvoice {

inline bool blocked(fcitx::CapabilityFlags flags) {
    return flags.testAny(fcitx::CapabilityFlag::PasswordOrSensitive) ||
           flags.test(fcitx::CapabilityFlag::Disable);
}

// One confirmed dictation in a single, continuously focused input context.
// The text on either side of the insertion never leaves the front end as
// plaintext. A moving window or any change to either side invalidates the span.
class EditTracker {
    static constexpr uint64_t lifetime = 60000000, settle = 1200000;
    static constexpr size_t maxChars = 4096, maxFieldBytes = 128 * 1024;
    using View = std::string_view;

    struct Anchor {
        size_t bytes = 0;
        size_t digest = 0;

        explicit Anchor(View text = {})
            : bytes(text.size()), digest(std::hash<View>{}(text)) {}
        bool matches(View text) const {
            return bytes == text.size() && digest == std::hash<View>{}(text);
        }
    };

    struct Span {
        fcitx::TrackableObjectReference<fcitx::InputContext> target;
        Anchor left, right;
        size_t start = 0;
        std::string original, current;
        uint64_t expiry = 0, due = 0;
        bool confirmed = false;
        bool editingStart = false, editingEnd = false;
    };

public:
    explicit EditTracker(fcitx::Instance &instance)
        : instance_(instance), learner_(instance.eventLoop()) {
        timer_ = instance.eventLoop().addTimeEvent(
            CLOCK_MONOTONIC, 0, 1000, [this](fcitx::EventSourceTime *, uint64_t) {
                submit();
                return true;
            });
        clear();
    }

    void clear() {
        timer_->setEnabled(false);
        span_.reset();
    }

    void arm(fcitx::InputContext *ic, const std::string &text) {
        clear();
        if (!eligible(ic) || text.empty() || !validLine(text)) {
            return;
        }
        auto &span = span_.emplace();
        span.target = ic->watch();
        span.expiry = fcitx::now(CLOCK_MONOTONIC) + lifetime;
        span.original = text;
        const auto &s = ic->surroundingText();
        if (s.isValid()) {
            const View field = s.text();
            size_t start = std::min(s.cursor(), s.anchor());
            size_t end = std::max(s.cursor(), s.anchor());
            if (!validField(field, end)) {
                return clear();
            }
            span.start = start;
            span.left = Anchor(field.substr(0, byteOffset(field, start)));
            span.right = Anchor(field.substr(byteOffset(field, end)));
        }
        // If no snapshot was available, both anchors are empty. The only
        // acceptable first echo is then the exact dictation as the whole field.
        schedule();
    }

    void onContext(fcitx::InputContextEvent &event) {
        using fcitx::EventType;
        if (!span_) {
            return;
        }
        auto *ic = event.inputContext();
        const auto type = event.type();
        if (type == EventType::InputContextFocusIn || !span_->target.get()) {
            return clear();
        }
        if (ic != span_->target.get()) {
            return;
        }
        if (type == EventType::InputContextFocusOut ||
            type == EventType::InputContextDestroyed ||
            (type == EventType::InputContextCapabilityAboutToChange &&
             !allowed(static_cast<fcitx::CapabilityEvent &>(event).newFlags()))) {
            return clear();
        }
        // Client resets often bracket a normal Rime edit. They do not
        // authorize a new range. Only a verified surrounding update can.
        if (type == EventType::InputContextSurroundingTextUpdated) {
            observe(ic);
        }
    }

    void beforeEnter(fcitx::InputContext *ic) {
        if (span_ && span_->target.get() == ic && !composing(ic)) {
            submit();
        }
    }

private:
    static bool allowed(fcitx::CapabilityFlags flags) {
        return flags.test(fcitx::CapabilityFlag::SurroundingText) && !blocked(flags);
    }

    static bool eligible(fcitx::InputContext *ic) {
        return ic && ic->hasFocus() && allowed(ic->capabilityFlags());
    }

    bool composing(fcitx::InputContext *ic) const {
        return instance_.isComposing(ic) || !ic->inputPanel().preedit().empty() ||
               !ic->inputPanel().clientPreedit().empty();
    }

    static bool validLine(View s) {
        return s.size() <= maxChars * 4 && s.find("\u0085") == View::npos &&
               s.find("\u2028") == View::npos && s.find("\u2029") == View::npos &&
               std::none_of(s.begin(), s.end(), [](unsigned char c) {
                   return c < 32 || c == 127;
               }) &&
               (s.empty() || fcitx::utf8::lengthValidated(s) <= maxChars);
    }

    static bool validField(View field, size_t end) {
        if (field.size() > maxFieldBytes || field.find('\0') != View::npos) {
            return false;
        }
        auto size = field.empty() ? 0 : fcitx::utf8::lengthValidated(field);
        return size != fcitx::utf8::INVALID_LENGTH && end <= size;
    }

    static size_t byteOffset(View s, size_t characters) {
        return characters ? fcitx::utf8::ncharByteLength(s.begin(), characters) : 0;
    }

    // Borrow only the committed span. Cursor and selection must both stay in
    // it, even when the front end offers the entire document.
    std::optional<View> readSpan(fcitx::InputContext *ic) const {
        const auto &s = ic->surroundingText();
        if (!s.isValid()) {
            return {};
        }
        const auto &p = *span_;
        const View field = s.text();
        if (field.size() < p.left.bytes + p.right.bytes || field.size() > maxFieldBytes ||
            !p.left.matches(field.substr(0, p.left.bytes)) ||
            !p.right.matches(field.substr(field.size() - p.right.bytes))) {
            return {};
        }
        View text = field.substr(p.left.bytes, field.size() - p.left.bytes - p.right.bytes);
        if (text.empty() || !validLine(text) || std::min(s.cursor(), s.anchor()) < p.start ||
            std::max(s.cursor(), s.anchor()) > p.start + fcitx::utf8::length(text)) {
            return {};
        }
        return text;
    }

    // Strip equal code points, never fractions of a multibyte character.
    // An insertion or deletion alone is meaningful only inside a Latin word.
    enum class Change { Untrusted, Incomplete, Replacement };

    static Change classify(Span &span) {
        const View before = span.original, after = span.current;
        size_t left = 0, right = 0;
        auto continuation = [](char c) { return (c & 0xc0) == 0x80; };
        const size_t common = std::min(before.size(), after.size());
        while (left < common && before[left] == after[left]) {
            ++left;
        }
        while (left && left < before.size() && continuation(before[left])) {
            --left;
        }
        while (right < common - left &&
               before[before.size() - right - 1] == after[after.size() - right - 1]) {
            ++right;
        }
        while (right && continuation(before[before.size() - right])) {
            --right;
        }
        if (!left && !right) {
            return Change::Untrusted;
        }
        span.editingStart = left == 0;
        span.editingEnd = right == 0;
        if (left + right == common) {
            auto letter = [](char c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); };
            View longer = before.size() > after.size() ? before : after;
            bool wordEdit = left && right && letter(longer[left - 1]) &&
                            letter(longer[longer.size() - right]) &&
                            std::all_of(longer.begin() + left, longer.end() - right, letter);
            return wordEdit ? Change::Replacement : Change::Incomplete;
        }
        return Change::Replacement;
    }

    void observe(fcitx::InputContext *ic) {
        auto &p = *span_;
        auto now = fcitx::now(CLOCK_MONOTONIC);
        if (now >= p.expiry || !eligible(ic)) {
            return clear();
        }
        auto text = readSpan(ic);
        if (!text) {
            return clear();
        }
        const auto &s = ic->surroundingText();
        if (!p.confirmed) {
            if (*text != p.original || s.cursor() != s.anchor() ||
                s.cursor() != p.start + fcitx::utf8::length(p.original)) {
                return clear();
            }
            p.confirmed = true;
            p.current = p.original;
            return;
        }
        if (composing(ic) || s.cursor() != s.anchor()) {
            p.due = 0;
            return schedule();
        }
        // Appending beside an unchanged boundary would extend our range
        // into ordinary typing, even if another word had already changed.
        if (text->size() > p.current.size() &&
            ((!p.editingEnd && text->substr(0, p.current.size()) == p.current) ||
             (!p.editingStart && text->substr(text->size() - p.current.size()) == p.current))) {
            return clear();
        }
        if (*text != p.current || !p.due) {
            p.current.assign(*text);
            if (p.current == p.original) {
                p.editingStart = p.editingEnd = false;
                p.due = 0;
            } else {
                auto change = classify(p);
                if (change == Change::Untrusted) {
                    return clear();
                }
                p.due = change == Change::Replacement ? now + settle : 0;
            }
            schedule();
        }
    }

    void schedule() {
        const auto &p = *span_;
        timer_->setTime(p.due ? std::min(p.due, p.expiry) : p.expiry);
        timer_->setOneShot();
    }

    void submit() {
        if (!span_) {
            return;
        }
        auto *ic = span_->target.get();
        if (!span_->due || fcitx::now(CLOCK_MONOTONIC) >= span_->expiry || !eligible(ic)) {
            return clear();
        }
        // A new Rime composition can start while the previous edit settles.
        // Require a fresh, committed echo after composing, without shortening
        // the observation window or polling the IM for its current preedit.
        if (composing(ic)) {
            span_->due = 0;
            return schedule();
        }
        const auto &s = ic->surroundingText();
        if (s.cursor() != s.anchor() || readSpan(ic) != View(span_->current)) {
            return clear();
        }
        auto line = span_->original + '\t' + span_->current;
        clear();
        if (learner_.start(Worker::Job::Learn)) {
            learner_.finish(line);
        }
    }

    fcitx::Instance &instance_;
    Worker learner_;
    std::optional<Span> span_;
    std::unique_ptr<fcitx::EventSourceTime> timer_;
};

} // namespace localvoice
