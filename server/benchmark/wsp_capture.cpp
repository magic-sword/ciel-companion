// Capture per-token activations of a GGUF model for weight-space programming (WSP).
//
// Built inside a llama.cpp source tree of the same release as the serving image (examples/wsp-capture).
// Input (-f): one sample per line, "group<TAB>prefix<TAB>reply", with "\n" escaped as a backslash-n.
// Only the reply tokens are summed, so the shared prompt does not dilute the contrast.
//
// Environment:
//   WSP_OUT      output directory (must exist)
//   WSP_TENSORS  comma-separated graph tensor names to sum per group, e.g. "l_last-15,attn_gated-15"
//   WSP_ROWS     comma-separated subset whose per-token reply rows are also written (float32)
//
// Output: <name>.<group>.sum.f32 (float64 sums stored as float32), <name>.rows.f32 + <name>.rows.tsv
// (group and sample per row), and summary.json with token counts and row widths.
#include "arg.h"
#include "common.h"
#include "llama.h"
#include "ggml.h"
#include "ggml-backend.h"

#include <clocale>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

struct capture {
    std::set<std::string> names, rows;
    std::string out, group;
    int sample = 0, n_tokens = 0, start = 0;
    std::map<std::string, std::map<std::string, std::vector<double>>> sums;  // name -> group -> sum
    std::map<std::string, std::map<std::string, long>> counts;
    std::map<std::string, long> width;
    std::map<std::string, FILE *> row_files, row_index;
    std::vector<float> buf;
    bool failed = false;
};

static std::set<std::string> split(const char * s) {
    std::set<std::string> out;
    if (!s) return out;
    std::stringstream ss(s);
    std::string item;
    while (std::getline(ss, item, ',')) if (!item.empty()) out.insert(item);
    return out;
}

static std::string unescape(const std::string & s) {
    std::string out;
    for (size_t i = 0; i < s.size(); ++i) {
        if (s[i] == '\\' && i + 1 < s.size() && s[i + 1] == 'n') { out += '\n'; ++i; }
        else if (s[i] == '\\' && i + 1 < s.size() && s[i + 1] == '\\') { out += '\\'; ++i; }
        else out += s[i];
    }
    return out;
}

static bool cb_eval(struct ggml_tensor * t, bool ask, void * user_data) {
    auto * c = (capture *) user_data;
    const bool wanted = c->names.count(t->name) > 0;
    if (ask) return wanted;
    if (!wanted) return true;
    if (t->type != GGML_TYPE_F32) { fprintf(stderr, "%s is not F32\n", t->name); c->failed = true; return true; }
    const int64_t n = ggml_nelements(t);
    int outer = GGML_MAX_DIMS - 1;
    while (outer > 0 && t->ne[outer] == 1) --outer;
    if (t->ne[outer] != c->n_tokens || n % c->n_tokens) {
        fprintf(stderr, "%s: token axis %lld does not match %d\n", t->name, (long long) t->ne[outer], c->n_tokens);
        c->failed = true;
        return true;
    }
    const long w = (long) (n / c->n_tokens);
    if (c->width.count(t->name) && c->width[t->name] != w) { c->failed = true; return true; }
    c->width[t->name] = w;
    c->buf.resize(n);
    if (!ggml_is_contiguous(t)) { fprintf(stderr, "%s is not contiguous\n", t->name); c->failed = true; return true; }
    ggml_backend_tensor_get(t, c->buf.data(), 0, n * sizeof(float));
    auto & sum = c->sums[t->name][c->group];
    if (sum.empty()) sum.assign(w, 0.0);
    for (int tok = c->start; tok < c->n_tokens; ++tok) {
        const float * row = c->buf.data() + (size_t) tok * w;
        for (long i = 0; i < w; ++i) sum[i] += row[i];
    }
    c->counts[t->name][c->group] += c->n_tokens - c->start;
    if (c->rows.count(t->name)) {
        std::string base = c->out + "/" + t->name;
        if (!c->row_files.count(t->name)) {
            c->row_files[t->name] = fopen((base + ".rows.f32").c_str(), "wb");
            c->row_index[t->name] = fopen((base + ".rows.tsv").c_str(), "w");
        }
        fwrite(c->buf.data() + (size_t) c->start * w, sizeof(float), (size_t) (c->n_tokens - c->start) * w, c->row_files[t->name]);
        for (int tok = c->start; tok < c->n_tokens; ++tok)
            fprintf(c->row_index[t->name], "%s\t%d\t%d\n", c->group.c_str(), c->sample, tok - c->start);
    }
    return true;
}

int main(int argc, char ** argv) {
    std::setlocale(LC_NUMERIC, "C");
    capture c;
    c.names = split(getenv("WSP_TENSORS"));
    c.rows = split(getenv("WSP_ROWS"));
    c.out = getenv("WSP_OUT") ? getenv("WSP_OUT") : "";
    if (c.names.empty() || c.out.empty()) { fprintf(stderr, "Set WSP_OUT and WSP_TENSORS\n"); return 1; }

    common_params params;
    common_init();
    if (!common_params_parse(argc, argv, params, LLAMA_EXAMPLE_COMMON)) return 1;
    params.cb_eval = cb_eval;
    params.cb_eval_user_data = &c;
    params.warmup = false;
    llama_backend_init();
    llama_numa_init(params.numa);
    auto init = common_init_from_params(params);
    llama_context * ctx = init->context();
    if (!ctx) { fprintf(stderr, "Failed to load the model\n"); return 1; }
    const llama_vocab * vocab = llama_model_get_vocab(llama_get_model(ctx));
    const bool add_bos = llama_vocab_get_add_bos(vocab);
    const int n_batch = (int) llama_n_ubatch(ctx);

    std::stringstream lines(params.prompt);
    std::string line;
    int skipped = 0;
    while (std::getline(lines, line)) {
        if (line.empty()) continue;
        const size_t a = line.find('\t'), b = line.find('\t', a + 1);
        if (a == std::string::npos || b == std::string::npos) { fprintf(stderr, "Bad line %d\n", c.sample); return 1; }
        const std::string prefix = unescape(line.substr(a + 1, b - a - 1));
        const std::string reply = unescape(line.substr(b + 1));
        auto head = common_tokenize(ctx, prefix, add_bos, true);
        auto full = common_tokenize(ctx, prefix + reply, add_bos, true);
        const bool aligned = full.size() > head.size() && std::equal(head.begin(), head.end(), full.begin());
        if (!aligned || (int) full.size() > n_batch) {
            fprintf(stderr, "Skip sample %d: %s\n", c.sample, aligned ? "longer than ubatch" : "prefix tokens differ");
            ++skipped; ++c.sample;
            continue;
        }
        c.group = line.substr(0, a);
        c.n_tokens = (int) full.size();
        c.start = (int) head.size();
        llama_memory_clear(llama_get_memory(ctx), true);
        common_batch batch = common_batch_get_one(ctx, full);
        if (llama_process(ctx, LLAMA_PROCESS_TYPE_DECODE, batch.get())) { fprintf(stderr, "Decode failed\n"); return 1; }
        if (c.failed) return 1;
        fprintf(stderr, "sample %d %s %d+%d\n", c.sample, c.group.c_str(), c.start, c.n_tokens - c.start);
        ++c.sample;
    }
    for (auto & f : c.row_files) fclose(f.second);
    for (auto & f : c.row_index) fclose(f.second);

    std::ofstream summary(c.out + "/summary.json");
    summary << "{\"samples\":" << c.sample << ",\"skipped\":" << skipped << ",\"tensors\":{";
    bool first = true;
    for (auto & [name, groups] : c.sums) {
        summary << (first ? "" : ",") << "\"" << name << "\":{\"width\":" << c.width[name] << ",\"tokens\":{";
        first = false;
        bool g1 = true;
        for (auto & [group, sum] : groups) {
            std::vector<float> f(sum.begin(), sum.end());
            FILE * fp = fopen((c.out + "/" + name + "." + group + ".sum.f32").c_str(), "wb");
            fwrite(f.data(), sizeof(float), f.size(), fp);
            fclose(fp);
            summary << (g1 ? "" : ",") << "\"" << group << "\":" << c.counts[name][group];
            g1 = false;
        }
        summary << "}}";
    }
    summary << "}}\n";
    llama_backend_free();
    return 0;
}
