// internvl_brain —— 用 InternVL3.5-1B 给机器狗生成回答，并在需要时决定猜拳出什么。
//
// 这个程序在 S100 上用 CPU 运行模型（llama.cpp），只使用 InternVL3.5-1B 这一个模型。
//
// 用法：internvl_brain 模型文件 [rps]
//       用户说的话从标准输入读入。
// 输出：一行 "SAY <回答>"；带 rps 参数时，再输出一行 "MOVE <ROCK|PAPER|SCISSORS>"。
//
// 编译（在 S100 上）。系统自带的模型库太旧，不认识这个模型的结构，所以要用板子上已有的新版库
// （以前的项目留下的编译产物）静态链接进来：
//   V=/opt/swarmx/rps-model/internvl-build/llama_cpp_python-0.3.22/vendor/llama.cpp
//   B=/opt/swarmx/rps-model/internvl-build/build
//   g++ -O2 -std=c++17 -I$V/include -I$V/ggml/include internvl_brain.cpp -o internvl_brain \
//       $B/llama/src/libllama.a $B/llama/ggml/src/libggml.a -ldl \
//       $B/llama/ggml/src/libggml-cpu.a $B/llama/ggml/src/libggml-base.a -lm -lpthread
#include <cstdio>
#include <iostream>
#include <iterator>
#include <memory>
#include <random>
#include <string>
#include <vector>

#include "llama.h"

namespace {

const char *SYSTEM_PROMPT =
    "你是一只叫大头的智能机器狗，会走路、会做表演、能陪人聊天。"
    "你没有手，但有一只灵巧手朋友，也就是一只机械手，它可以替你出拳。\n"
    "回答要求：用简体中文，口语化，只说一两句话，不超过30个字，不用表情符号。\n"
    "别人问你能做什么时，你回答：我会走路、做表演、陪人聊天，还能请我的机械手朋友帮我出拳！\n"
    "只有当别人邀请你猜拳、玩石头剪刀布，或者让你出拳时，你才回答这句话："
    "好呀！我没有手，我来请机械手帮我出拳。不要说出拳的结果。";

const char *MOVE_GRAMMAR = "root ::= \"ROCK\" | \"PAPER\" | \"SCISSORS\"";
const char *MOVES[] = {"ROCK", "PAPER", "SCISSORS"};
const int CONTEXT_SIZE = 1024;   // 上下文长度（词元数）
const int REPLY_TOKENS = 64;     // 回答最多生成多少个词元
const int THREADS = 4;           // 用几个 CPU 核心算

using ModelPtr = std::unique_ptr<llama_model, decltype(&llama_model_free)>;
using ContextPtr = std::unique_ptr<llama_context, decltype(&llama_free)>;
using SamplerPtr = std::unique_ptr<llama_sampler, decltype(&llama_sampler_free)>;

std::string trim(const std::string &text) {
    const auto begin = text.find_first_not_of(" \t\r\n");
    if (begin == std::string::npos) {
        return "";
    }
    const auto end = text.find_last_not_of(" \t\r\n");
    return text.substr(begin, end - begin + 1);
}

ContextPtr make_context(llama_model *model) {
    auto params = llama_context_default_params();
    params.n_ctx = CONTEXT_SIZE;
    params.n_batch = CONTEXT_SIZE;
    params.n_threads = THREADS;
    params.n_threads_batch = THREADS;
    return ContextPtr(llama_init_from_model(model, params), llama_free);
}

// 按模型自带的对话格式，把几条消息拼成提示词
std::string apply_template(const llama_model *model, const std::vector<llama_chat_message> &messages) {
    const char *template_name = llama_model_chat_template(model, nullptr);
    std::vector<char> buffer(8192);
    int size = llama_chat_apply_template(template_name, messages.data(), messages.size(), true,
                                         buffer.data(), buffer.size());
    if (size < 0) {  // 缓冲区不够大：返回值是需要的长度（负数）
        buffer.resize(static_cast<size_t>(-size) + 1);
        size = llama_chat_apply_template(template_name, messages.data(), messages.size(), true,
                                         buffer.data(), buffer.size());
    }
    return size > 0 ? std::string(buffer.data(), static_cast<size_t>(size)) : std::string();
}

bool evaluate(llama_context *context, const llama_vocab *vocab, const std::string &text) {
    std::vector<llama_token> tokens(CONTEXT_SIZE);
    const int count = llama_tokenize(vocab, text.data(), static_cast<int32_t>(text.size()), tokens.data(),
                                     static_cast<int32_t>(tokens.size()), true, true);
    if (count <= 0 || count >= CONTEXT_SIZE) {
        return false;
    }
    tokens.resize(static_cast<size_t>(count));
    return llama_decode(context, llama_batch_get_one(tokens.data(), count)) == 0;
}

SamplerPtr make_sampler(const llama_vocab *vocab, const char *grammar) {
    SamplerPtr chain(llama_sampler_chain_init(llama_sampler_chain_default_params()), llama_sampler_free);
    if (grammar) {
        // 限定输出只能是某几个词，模型就不会答非所问（这一步必须用到模型的词表）
        llama_sampler_chain_add(chain.get(), llama_sampler_init_grammar(vocab, grammar, "root"));
    }
    if (!grammar) {
        llama_sampler_chain_add(chain.get(), llama_sampler_init_top_k(40));
        llama_sampler_chain_add(chain.get(), llama_sampler_init_top_p(0.9, 1));
    }
    llama_sampler_chain_add(chain.get(), llama_sampler_init_temp(grammar ? 1.0f : 0.7f));
    llama_sampler_chain_add(chain.get(), llama_sampler_init_dist(std::random_device{}()));
    return chain;
}

// 生成文字，直到模型停下来或者超过上限。只保留第一行。
std::string generate(llama_context *context, const llama_vocab *vocab, llama_sampler *sampler, int max_tokens) {
    std::string out;
    char piece[256];
    for (int step = 0; step < max_tokens; ++step) {
        const llama_token token = llama_sampler_sample(sampler, context, -1);
        if (llama_vocab_is_eog(vocab, token)) {
            break;
        }
        const int bytes = llama_token_to_piece(vocab, token, piece, sizeof(piece), 0, false);
        if (bytes < 0) {
            break;
        }
        out.append(piece, bytes);
        const auto newline = out.find('\n');
        if (newline != std::string::npos) {
            out.resize(newline);
            break;
        }
        std::vector<llama_token> next{token};
        if (llama_decode(context, llama_batch_get_one(next.data(), 1)) != 0) {
            break;
        }
    }
    return trim(out);
}

}  // namespace

int main(int argc, char **argv) {
    if (argc < 2 || argc > 3 || (argc == 3 && std::string(argv[2]) != "rps")) {
        std::cerr << "Usage: internvl_brain MODEL [rps], with the utterance on standard input\n";
        return 2;
    }
    const bool want_move = argc == 3;
    const std::string utterance = trim(std::string(std::istreambuf_iterator<char>(std::cin),
                                                   std::istreambuf_iterator<char>()));
    if (utterance.empty()) {
        std::cerr << "No utterance on standard input\n";
        return 2;
    }

    llama_log_set([](ggml_log_level level, const char *message, void *) {
        if (level == GGML_LOG_LEVEL_ERROR) {
            std::fputs(message, stderr);
        }
    }, nullptr);
    llama_backend_init();
    int result = 0;
    {
        const ModelPtr model(llama_model_load_from_file(argv[1], llama_model_default_params()), llama_model_free);
        if (!model) {
            std::cerr << "Could not load the model file\n";
            llama_backend_free();
            return 1;
        }
        auto *vocab = llama_model_get_vocab(model.get());

        {   // 生成回答
            const ContextPtr context = make_context(model.get());
            const std::string prompt = apply_template(model.get(), {{"system", SYSTEM_PROMPT},
                                                                    {"user", utterance.c_str()}});
            if (!context || prompt.empty() || !evaluate(context.get(), vocab, prompt)) {
                std::cerr << "Could not evaluate the prompt for the reply\n";
                result = 1;
            } else {
                const std::string reply = generate(context.get(), vocab,
                                                   make_sampler(vocab, nullptr).get(), REPLY_TOKENS);
                if (!reply.empty()) {
                    std::cout << "SAY " << reply << '\n';
                }
            }
        }
        if (want_move) {   // 决定出什么拳
            const ContextPtr context = make_context(model.get());
            const std::string prompt = apply_template(model.get(), {{"user", utterance.c_str()}});
            if (!context || prompt.empty() || !evaluate(context.get(), vocab, prompt)) {
                std::cerr << "Could not evaluate the prompt for the move\n";
                result = 1;
            } else {
                const std::string move = generate(context.get(), vocab,
                                                  make_sampler(vocab, MOVE_GRAMMAR).get(), 12);
                if (move == MOVES[0] || move == MOVES[1] || move == MOVES[2]) {
                    std::cout << "MOVE " << move << '\n';
                } else {
                    std::cerr << "The model did not choose a valid move\n";
                    result = 1;
                }
            }
        }
    }
    llama_backend_free();
    return result;
}
