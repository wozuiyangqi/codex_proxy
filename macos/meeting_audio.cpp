// Offline, single-block worker. Input is bounded mono signed 16-bit PCM on stdin.
// No user file paths or shell commands. Stdout is private JSON Lines to the parent.
#include "c-api.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <map>
#include <string>
#include <vector>

namespace {
constexpr int hz = 16000;
struct Span { int start, end, speaker; };

void progress(int value) {
    static int previous = -1;
    if (value > previous) {
        std::cout << "{\"progress\":" << value << "}" << std::endl;
        previous = value;
    }
}

int onSegment(int done, int total, void *) {
    if (total > 0) progress(std::min(65, 65 * done / total));
    return 0;
}

std::vector<Span> separate(const std::vector<float>& pcm, int hint) {
    SherpaOnnxOfflineSpeakerDiarizationConfig c{};
    c.segmentation.pyannote.model = "segment.onnx";
    c.segmentation.pyannote.window_shift_ratio = 0.25f;
    c.segmentation.num_threads = 2;
    c.segmentation.provider = "cpu";
    c.embedding = {"voice.onnx", 3, 0, "cpu"};
    c.clustering.num_clusters = hint > 0 ? hint : -1;
    // Short recordings give clustering few windows to compare. Keep distinct
    // candidates for the recording-wide pass before discarding a quiet voice.
    c.clustering.threshold = pcm.size() <= hz * 60 ? 0.75f : 0.82f;
    c.min_duration_on = 0.30f;
    c.min_duration_off = 0.50f;
    auto engine = SherpaOnnxCreateOfflineSpeakerDiarization(&c);
    if (!engine) std::exit(3);
    auto result = SherpaOnnxOfflineSpeakerDiarizationProcessWithCallback(
        engine, pcm.data(), static_cast<int>(pcm.size()), onSegment, nullptr);
    if (!result) std::exit(4);
    int n = SherpaOnnxOfflineSpeakerDiarizationResultGetNumSegments(result);
    std::vector<Span> spans;
    if (n > 0) {
        auto rows = SherpaOnnxOfflineSpeakerDiarizationResultSortByStartTime(result);
        if (!rows) std::exit(4);
        for (int i = 0; i < n; ++i) {
            int a = std::max(0, static_cast<int>(rows[i].start * hz));
            int b = std::min(static_cast<int>(pcm.size()), static_cast<int>(rows[i].end * hz));
            if (b-a > hz / 5) spans.push_back({a, b, rows[i].speaker});
        }
        SherpaOnnxOfflineSpeakerDiarizationDestroySegment(rows);
    }
    SherpaOnnxOfflineSpeakerDiarizationDestroyResult(result);
    SherpaOnnxDestroyOfflineSpeakerDiarization(engine);
    return spans;
}

void embed(const std::map<int, std::vector<float>>& voices) {
    SherpaOnnxSpeakerEmbeddingExtractorConfig config{"voice.onnx", 3, 0, "cpu"};
    auto engine = SherpaOnnxCreateSpeakerEmbeddingExtractor(&config);
    if (!engine) std::exit(3);
    auto dim = SherpaOnnxSpeakerEmbeddingExtractorDim(engine);
    for (const auto& [who, voice] : voices) {
        auto stream = SherpaOnnxSpeakerEmbeddingExtractorCreateStream(engine);
        if (!stream) std::exit(3);
        SherpaOnnxOnlineStreamAcceptWaveform(stream, hz, voice.data(), voice.size());
        SherpaOnnxOnlineStreamInputFinished(stream);
        if (SherpaOnnxSpeakerEmbeddingExtractorIsReady(engine, stream)) {
            auto v = SherpaOnnxSpeakerEmbeddingExtractorComputeEmbedding(engine, stream);
            if (v) {
                std::cout << "{\"speaker\":" << who << ",\"vector\":[";
                for (int i = 0; i < dim; ++i)
                    std::cout << (i ? "," : "") << (std::isfinite(v[i]) ? v[i] : 0.0f);
                std::cout << "]}" << std::endl;
                SherpaOnnxSpeakerEmbeddingExtractorDestroyEmbedding(v);
            }
        }
        SherpaOnnxDestroyOnlineStream(stream);
    }
    SherpaOnnxDestroySpeakerEmbeddingExtractor(engine);
}

// The first pass links local labels across blocks. It may be checkpointed.
void vectors(const std::vector<float>& pcm, std::vector<Span> spans) {
    std::sort(spans.begin(), spans.end(), [](Span a, Span b) {
        return a.end - a.start > b.end - b.start;
    });
    std::map<int, std::vector<float>> voices;
    for (auto span : spans) {
        auto& data = voices[span.speaker];
        int length = std::min(span.end - span.start, hz * 12 - static_cast<int>(data.size()));
        if (length > 0)
            data.insert(data.end(), pcm.begin() + span.start, pcm.begin() + span.start + length);
    }
    embed(voices);
}

// Second pass: bounded, isolated clips on stdin, no ASR or filesystem paths.
int profiles() {
    std::map<int, std::vector<float>> voices;
    int32_t count = 0;
    if (std::fread(&count, sizeof(count), 1, stdin) != 1 || count < 1 || count > 24)
        return 2;
    for (int i = 0; i < count; ++i) {
        int32_t n = 0;
        if (std::fread(&n, sizeof(n), 1, stdin) != 1 || n < hz/2 || n > 12*hz)
            return 2;
        std::vector<int16_t> buf(n);
        if (std::fread(buf.data(), sizeof(int16_t), n, stdin) != buf.size()) return 2;
        auto& data = voices[i];
        data.reserve(n);
        for (auto sample : buf) data.push_back(sample / 32768.f);
    }
    if (std::fgetc(stdin) != EOF || std::ferror(stdin)) return 2;
    embed(voices);
    return 0;
}

// Keep each utterance short enough for the recognizer, splitting at a low-energy pause.
int split(const std::vector<float>& pcm, int a, int b) {
    if (b - a <= 24 * hz) return b;
    double lowest = 1e12;
    int best = a + 20 * hz;
    for (int p = a + 15 * hz; p <= a + 22 * hz; p += hz / 20) {
        double energy = 0;
        for (int j = p - hz / 16; j < p + hz / 16; ++j) energy += pcm[j] * pcm[j];
        if (energy <= lowest) { lowest = energy; best = p; }
    }
    return best;
}

void recognize(const std::vector<float>& pcm, const std::vector<Span>& spans) {
    SherpaOnnxOfflineRecognizerConfig c{};
    c.feat_config.sample_rate = hz;
    c.feat_config.feature_dim = 80;
    c.model_config.sense_voice = {"asr.onnx", "auto", 1};
    c.model_config.tokens = "tokens.txt";
    c.model_config.num_threads = 3;
    c.model_config.provider = "cpu";
    c.decoding_method = "greedy_search";
    auto engine = SherpaOnnxCreateOfflineRecognizer(&c);
    if (!engine) std::exit(3);
    for (size_t i = 0; i < spans.size(); ++i) {
        const auto& s = spans[i];
        int previous = i ? spans[i-1].end : 0;
        int next = i+1 < spans.size() ? spans[i+1].start : static_cast<int>(pcm.size());
        for (int a = s.start, b; a < s.end; a = b) {
            b = split(pcm, a, s.end);
            int from = a == s.start ? std::min(a, std::max(previous, a - hz / 4)) : a;
            int to = b == s.end ? std::max(b, std::min(next, b + hz / 5)) : b;
            auto stream = SherpaOnnxCreateOfflineStream(engine);
            if (!stream) std::exit(3);
            SherpaOnnxAcceptWaveformOffline(stream, hz, pcm.data() + from, to - from);
            SherpaOnnxDecodeOfflineStream(engine, stream);
            auto r = SherpaOnnxGetOfflineStreamResult(stream);
            if (!r || !r->text) std::exit(5);
            std::cout << "{\"start\":" << a/16 << ",\"end\":" << b/16
                      << ",\"speaker\":" << s.speaker << ",\"text\":\"";
            for (unsigned char ch : std::string(r->text)) {
                if (ch == '"' || ch == '\\') std::cout << '\\';
                if (ch >= 32) std::cout << ch;
            }
            std::cout << "\"}" << std::endl;
            SherpaOnnxDestroyOfflineRecognizerResult(r);
            SherpaOnnxDestroyOfflineStream(stream);
            progress(68 + 31 * b / static_cast<int>(pcm.size()));
        }
    }
    SherpaOnnxDestroyOfflineRecognizer(engine);
}

} // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "--profiles") return profiles();
    if (argc == 2 && std::string(argv[1]) == "--check") {
        std::cout << "sherpa-onnx " << SherpaOnnxGetVersionStr() << " · ORT "
                  << SherpaOnnxGetOnnxruntimeVersionStr() << std::endl;
        return 0;
    }
    if (argc != 3) return 1;
    std::array<int16_t, hz> buf;
    std::vector<float> pcm;
    while (size_t n = std::fread(buf.data(), sizeof(int16_t), buf.size(), stdin)) {
        if (pcm.size() + n > hz * 360) return 2;
        for (size_t i = 0; i < n; ++i) pcm.push_back(buf[i] / 32768.f);
    }
    if (std::ferror(stdin) || pcm.empty()) return 2;
    progress(0);
    auto spans = separate(pcm, std::atoi(argv[1]));
    if (!spans.empty()) {
        if (std::atoi(argv[2])) vectors(pcm, spans);
        progress(68);
        recognize(pcm, spans);
    }
    progress(100);
}
