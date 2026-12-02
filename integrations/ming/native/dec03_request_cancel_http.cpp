// Runs the real native HTTP parser/transport with a deterministic fake engine.
// Only socket pairs or ephemeral loopback TCP are used. No models, services or GPU.
#ifdef TEST_PARALLEL
#include "app/server/parallel_http.cpp"
#else
#include "app/server/http.cpp"
#endif
#include "app/server/model_slots.h"
#include <atomic>
#include <cassert>
#include <condition_variable>
#include <csignal>
#include <iomanip>
#include <sstream>
#include <future>

namespace engine::debug {
bool log_enabled() { return false; }
void log_message(std::string_view) {}
}
using namespace std::chrono_literals;
using namespace minitts::server;
using engine::runtime::check_request_not_cancelled;
using engine::runtime::RequestCancelledError;

std::string hex_number(unsigned value, size_t length) {
    std::ostringstream s; s << std::hex << std::setfill('0') << std::setw(length) << value;
    return s.str();
}
struct Identity {
    std::string id, key;
    explicit Identity(unsigned n) : id(hex_number(n, 32)), key(hex_number(n + 1000, 64)) {}
};
std::string request(std::string path, const Identity * identity,
                    std::string input = "fast", std::string model = "fake-ming",
                    std::string extra = "") {
    const auto body = "{\"model\":\"" + model + "\",\"input\":\"" + input + "\"}";
    std::string headers = "POST " + path + " HTTP/1.1\r\nHost: fixture\r\n";
    if (identity)
        headers += "X-AudioCpp-Cooperative-Cancel: true\r\nX-AudioCpp-Request-Id: " +
                   identity->id + "\r\nX-AudioCpp-Cancel-Key: " + identity->key + "\r\n";
    return headers + extra + "Content-Length: " + std::to_string(body.size()) + "\r\n\r\n" + body;
}
void require(bool okay, const char * what) {
    if (!okay) throw std::runtime_error(what);
}
int status(const std::string & response) {
    require(response.rfind("HTTP/1.1 ", 0) == 0, "invalid HTTP fixture response");
    return std::stoi(response.substr(9, 3));
}
void expect_status(const std::string & response, int expected) {
    if (status(response) != expected) {
        // Response bodies and capability headers are deliberately not logged.
        throw std::runtime_error("HTTP status " + std::to_string(status(response)) +
                                 ", expected " + std::to_string(expected));
    }
}
template<class Predicate> void until(Predicate predicate) {
    const auto deadline = std::chrono::steady_clock::now() + 2s;
    while (!predicate()) {
        if (std::chrono::steady_clock::now() >= deadline)
            throw std::runtime_error("fixture barrier timed out");
        std::this_thread::yield();
    }
}

struct FakeBackend final : IHttpHandler {
    ModelSlots slots;
    std::mutex mutex;
    std::condition_variable cv;
    bool entered = false, released = false;
    bool ignore_cancel = false;
    std::atomic<int> calls{0}, cancelled{0}, generated{0}, token_steps{0};
    HttpResponse handle(const HttpRequest & r) override {
        ++calls;
        const auto input = engine::io::json::require_string(
            engine::io::json::parse(r.body), "input");
        try {
            auto lease = slots.acquire_run(0, "fake-ming", r.cancellation_requested);
            if (input == "blocked") {
                std::unique_lock<std::mutex> lock(mutex);
                entered = true; cv.notify_all();
                if (!cv.wait_for(lock, 2s, [&]{return released;}))
                    throw std::runtime_error("fake backend was never released");
            }
            if (input == "throw") throw std::runtime_error("synthetic backend failure");
            // Same admission/chunk/token cancellation function used by Ming.
            for (int chunk = 0; chunk < 3; ++chunk) {
                if (!ignore_cancel) check_request_not_cancelled(r.cancellation_requested);
                for (int token = 0; token < 4; ++token) {
                    if (!ignore_cancel) check_request_not_cancelled(r.cancellation_requested);
                    ++token_steps;
                }
            }
            if (!ignore_cancel) check_request_not_cancelled(r.cancellation_requested);
            ++generated;
            return json_response("{\"synthetic_audio\":\"accepted\"}");
        } catch (const RequestCancelledError &) {
            ++cancelled; throw;
        }
    }
    void wait_entered() {
        std::unique_lock<std::mutex> lock(mutex);
        require(cv.wait_for(lock, 2s, [&]{return entered;}), "fake engine did not enter");
    }
    void release() {
        { std::lock_guard<std::mutex> lock(mutex); released = true; }
        cv.notify_all();
    }
};

struct Connection {
    int client = -1;
    std::thread worker;
    explicit Connection(FakeBackend & backend, bool tcp = false) {
        int server = -1;
        if (!tcp) {
            int pair[2]; require(socketpair(AF_UNIX, SOCK_STREAM, 0, pair) == 0, "socketpair");
            server = pair[0]; client = pair[1];
        } else {
            int listener = socket(AF_INET, SOCK_STREAM, 0);
            require(listener >= 0, "TCP listener");
            sockaddr_in addr{}; addr.sin_family = AF_INET;
            addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK); addr.sin_port = 0;
            require(bind(listener, reinterpret_cast<sockaddr *>(&addr), sizeof(addr)) == 0, "TCP bind");
            require(listen(listener, 1) == 0, "TCP listen");
            socklen_t len = sizeof(addr);
            require(getsockname(listener, reinterpret_cast<sockaddr *>(&addr), &len) == 0, "TCP port");
            client = socket(AF_INET, SOCK_STREAM, 0);
            require(connect(client, reinterpret_cast<sockaddr *>(&addr), sizeof(addr)) == 0, "TCP connect");
            server = accept(listener, nullptr, nullptr); close(listener);
            require(server >= 0, "TCP accept");
        }
        timeval timeout{2, 0};
        setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
        setsockopt(client, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout));
        worker = std::thread([server, &backend] {
            minitts::server::handle_client(server, backend, 64 * 1024);
#ifdef TEST_PARALLEL
            close(server);  // The production parallel worker owns its socket.
#endif
        });
    }
    ~Connection() {
        if (client >= 0) { shutdown(client, SHUT_RDWR); close(client); }
        if (worker.joinable()) worker.join();
    }
    void write(const std::string & text) {
        size_t offset = 0;
        while (offset < text.size()) {
            const auto n = send(client, text.data() + offset, text.size() - offset, MSG_NOSIGNAL);
            require(n > 0, "fixture send failed"); offset += static_cast<size_t>(n);
        }
    }
    void half_close() { require(shutdown(client, SHUT_WR) == 0, "half-close failed"); }
    void disconnect() { close(client); client = -1; }
    std::string read() {
        std::string result; char buffer[1024];
        for (;;) {
            const auto n = recv(client, buffer, sizeof(buffer), 0);
            if (n == 0) break;
            require(n > 0, "fixture receive timeout");
            result.append(buffer, static_cast<size_t>(n));
            require(result.size() < 64 * 1024, "unexpected fixture response size");
        }
        if (worker.joinable()) worker.join();
        return result;
    }
    void join() { if (worker.joinable()) worker.join(); }
};
std::string call(FakeBackend & backend, const std::string & text) {
    Connection connection(backend);
    connection.write(text); connection.half_close();
    return connection.read();
}
void reserve(FakeBackend & backend, const Identity & identity) {
    auto reply = call(backend, request("/v1/audio/speech/requests", &identity));
    expect_status(reply, 201);
    require(reply.find("X-AudioCpp-Cancellation-Protocol: lease-v1") != std::string::npos,
            "missing capability acknowledgement");
}

void registry_tests() {
    std::atomic<int64_t> now{1000};
    SpeechCancellationRegistry r([&]{return now.load();});
    Identity a(800), b(801);
    require(r.reserve(a.id, a.key, "m") == 201, "reserve");
    require(r.reserve(a.id, a.key, "m") == 409, "duplicate reserve");
    require(r.cancel(a.id, b.key, "m") == 404, "wrong owner");
    require(r.cancel(a.id, a.key, "other") == 404, "wrong model");
    require(r.cancel(b.id, b.key, "m") == 404, "unknown");
    require(r.cancel(a.id, a.key, "m") == 202, "pre-cancel");
    require(r.cancel(a.id, a.key, "m") == 202, "idempotent pre-cancel");
    require(r.begin(a.id, a.key, "m").status == 499, "cancel before admission");
    now += SpeechCancellationRegistry::kReservationMs;
    require(r.begin(a.id, a.key, "m").status == 404, "expired reservation");
    std::cout << "PASS registry_identity_precancel_expiry\n";

    require(r.reserve(a.id, a.key, "m") == 201, "fresh reservation");
    auto lease = r.begin(a.id, a.key, "m");
    auto old_check = lease.lease->check();
    require(!old_check(), "fresh active lease");
    require(r.begin(a.id, a.key, "m").status == 409, "duplicate synthesis");
    now += SpeechCancellationRegistry::kRunMs;
    require(old_check(), "active deadline requests cancellation");
    require(r.reserve(a.id, b.key, "m") == 409, "active lease cannot expire out");
    require(r.cancel(a.id, a.key, "m") == 202, "active cancellation requested");
    lease.lease.reset();
    require(r.cancel(a.id, a.key, "m") == 200, "finished state");
    now += SpeechCancellationRegistry::kFinishedMs;
    require(r.reserve(a.id, b.key, "m") == 201, "new authority after retention");
    auto next = r.begin(a.id, b.key, "m");
    require(r.cancel(a.id, a.key, "m") == 404, "late old authority rejected");
    require(!next.lease->check()() && old_check(), "generation state is independent");
    next.lease.reset();
    std::cout << "PASS registry_deadline_retains_active_and_late_cancel_isolated\n";

    SpeechCancellationRegistry bounded([&]{return now.load();});
    for (unsigned i = 0; i < SpeechCancellationRegistry::kMaxEntries; ++i)
        require(bounded.reserve(Identity(i).id, Identity(i).key, "m") == 201, "fill bounded registry");
    require(bounded.reserve(Identity(999).id, Identity(999).key, "m") == 503, "registry cap");
    now += SpeechCancellationRegistry::kReservationMs;
    require(bounded.reserve(Identity(999).id, Identity(999).key, "m") == 201 &&
            bounded.size() == 1, "expired reservations reclaimed");
    std::cout << "PASS registry_capacity_is_bounded\n";

    for (unsigned i = 0; i < 32; ++i) {
        SpeechCancellationRegistry race;
        Identity identity(900 + i);
        require(race.reserve(identity.id, identity.key, "m") == 201, "race reserve");
        auto running = race.begin(identity.id, identity.key, "m");
        std::atomic<bool> go{false}; int cancelled_status = 0;
        std::thread canceller([&] {
            until([&]{return go.load();});
            cancelled_status = race.cancel(identity.id, identity.key, "m");
        });
        go = true; running.lease.reset(); canceller.join();
        require(cancelled_status == 200 || cancelled_status == 202, "cancel/finish race");
        require(race.cancel(identity.id, identity.key, "m") == 200, "race terminal state");
    }
    std::cout << "PASS registry_completion_cancel_race_32_repeats\n";
}

void http_tests() {
    {
        FakeBackend backend;
        auto cap = call(backend, request("/v1/audio/speech/capabilities", nullptr));
        expect_status(cap, 200);
        require(cap.find("\"native_protocol\":\"lease-v1\"") != std::string::npos &&
                backend.calls == 0, "capabilities must not invoke model");
        expect_status(call(backend, request("/v1/audio/speech", nullptr)), 200);
        require(backend.calls == 1 && backend.generated == 1, "ordinary request unchanged");
        auto missing = request("/v1/audio/speech", nullptr, "fast", "fake-ming",
                               "X-AudioCpp-Cooperative-Cancel: true\r\n");
        expect_status(call(backend, missing), 400);
        require(backend.calls == 1, "missing authority rejected before model");
        std::cout << "PASS http_capability_no_inference_default_and_missing_authority\n";
    }
    {
        FakeBackend backend; Identity id(1), wrong(2);
        reserve(backend, id);
        expect_status(call(backend, request("/v1/audio/speech/requests", &id)), 409);
        Identity mixed = id; mixed.key = wrong.key;
        expect_status(call(backend, request("/v1/audio/speech/cancel", &mixed)), 404);
        expect_status(call(backend, request("/v1/audio/speech/cancel", &id, "fast", "other")), 404);
        auto duplicate = request("/v1/audio/speech", &id, "fast", "fake-ming",
                                 "X-AudioCpp-Cancel-Key: " + wrong.key + "\r\n");
        expect_status(call(backend, duplicate), 400);
        expect_status(call(backend, request("/v1/audio/speech/cancel", &id)), 202);
        expect_status(call(backend, request("/v1/audio/speech/cancel", &id)), 202);
        expect_status(call(backend, request("/v1/audio/speech", &id)), 499);
        require(backend.calls == 0, "cancelled reservation cannot begin inference");
        std::cout << "PASS http_wrong_owner_duplicate_headers_and_cancel_before_admission\n";
    }
    for (bool tcp : {false, true}) {
        FakeBackend backend; Identity id(tcp ? 11 : 10); reserve(backend, id);
        Connection speech(backend, tcp);
        speech.write(request("/v1/audio/speech", &id, "blocked"));
        speech.half_close(); backend.wait_entered();
        require(backend.slots.active() == 1, "half-close must retain valid request");
        backend.release();
        auto reply = speech.read(); expect_status(reply, 200);
        require(backend.generated == 1 && backend.cancelled == 0 && backend.slots.active() == 0,
                "half-close response and release");
        std::cout << "PASS http_" << (tcp ? "tcp" : "socketpair") << "_half_close_preserves_response\n";
    }
    for (bool tcp : {false, true}) {
        FakeBackend backend; Identity id(tcp ? 21 : 20); reserve(backend, id);
        Connection speech(backend, tcp);
        speech.write(request("/v1/audio/speech", &id, "blocked"));
        backend.wait_entered(); speech.disconnect();
        auto reply = call(backend, request("/v1/audio/speech/cancel", &id));
        expect_status(reply, 202);
        require(reply.find("\"state\":\"requested\"") != std::string::npos, "ack must mean requested");
        require(backend.slots.active() == 1, "cancel ack cannot free occupied model");
        backend.release(); speech.join();
        require(backend.generated == 0 && backend.cancelled == 1 && backend.slots.active() == 0,
                "explicit cancel reaches checkpoint and releases");
        Identity next(tcp ? 23 : 22); reserve(backend, next);
        expect_status(call(backend, request("/v1/audio/speech", &next)), 200);
        std::cout << "PASS http_" << (tcp ? "tcp" : "socketpair") << "_disconnect_explicit_cancel_and_next_turn\n";
    }
    {
        FakeBackend backend; Identity a(30), b(31), c(32);
        reserve(backend, a); reserve(backend, b);
        Connection first(backend); first.write(request("/v1/audio/speech", &a, "blocked"));
        backend.wait_entered();
        Connection queued(backend); queued.write(request("/v1/audio/speech", &b));
        until([&]{return backend.slots.state().waiting_requests == 1;});
        expect_status(call(backend, request("/v1/audio/speech/cancel", &b)), 202);
        expect_status(queued.read(), 499);
        require(backend.slots.active() == 1 && backend.slots.state().waiting_requests == 0,
                "queued cancel must preserve active owner");
        backend.release(); expect_status(first.read(), 200);
        reserve(backend, c);
        expect_status(call(backend, request("/v1/audio/speech", &c)), 200);
        require(backend.slots.active() == 0, "queued lease leak");
        std::cout << "PASS http_queued_cancel_preserves_holder_and_next_turn\n";
    }
    {
        FakeBackend backend; backend.ignore_cancel = true; Identity id(40);
        reserve(backend, id);
        Connection speech(backend); speech.write(request("/v1/audio/speech", &id, "blocked"));
        backend.wait_entered();
        expect_status(call(backend, request("/v1/audio/speech/cancel", &id)), 202);
        require(backend.slots.active() == 1 && !backend.slots.try_acquire(),
                "noncooperative model must remain occupied");
        backend.release();
        expect_status(speech.read(), 499);
        require(backend.generated == 1 && backend.slots.active() == 0,
                "transport discards late output after real backend exit");
        std::cout << "PASS http_ignoring_backend_retains_lease_and_late_result_rejected\n";
    }
    {
        FakeBackend backend; Identity a(50), b(51);
        reserve(backend, a);
        expect_status(call(backend, request("/v1/audio/speech", &a)), 200);
        reserve(backend, b);
        Connection speech(backend); speech.write(request("/v1/audio/speech", &b, "blocked"));
        backend.wait_entered();
        expect_status(call(backend, request("/v1/audio/speech/cancel", &a)), 200);
        require(backend.slots.active() == 1, "old cancel cannot release new lease");
        backend.release(); expect_status(speech.read(), 200);
        require(backend.generated == 2 && backend.cancelled == 0, "old cancel cannot alter new turn");
        std::cout << "PASS http_late_cancel_does_not_affect_new_request\n";
    }
    {
        FakeBackend backend; Identity a(60), b(61);
        reserve(backend, a);
        expect_status(call(backend, request("/v1/audio/speech", &a, "throw")), 500);
        require(backend.slots.active() == 0, "exception lease leak");
        reserve(backend, b);
        expect_status(call(backend, request("/v1/audio/speech", &b)), 200);
        std::cout << "PASS http_backend_error_releases_lease\n";
    }
}
int main() {
    // Same SIGPIPE policy as app/server/main.cpp, not a synthetic disconnect probe.
    std::signal(SIGPIPE, SIG_IGN);
    engine::io::json::enable_serialized_json_parsing();
    try {
        registry_tests();
        http_tests();
#ifdef TEST_PARALLEL
        std::cout << "RESULT parallel HTTP lease-v1 offline contract PASS\n";
#else
        std::cout << "RESULT legacy HTTP lease-v1 offline contract PASS\n";
#endif
        return 0;
    } catch (const std::exception & e) {
        std::cerr << "FAIL " << e.what() << "\n"; return 1;
    }
}
