#!/bin/bash
# 在 S100 上编译 internvl_brain（和 internvl_brain.cpp 放在同一个目录里）。
# 用法：bash build_internvl_brain.sh
set -e
cd "$(dirname "$0")"

# 系统自带的模型库太旧，不认识 InternVL3.5-1B 的模型结构，所以用板子上已有的新版库。
# 这套库是以前的项目留下的编译产物，位于 /opt/swarmx/rps-model/internvl-build 下。
V=/opt/swarmx/rps-model/internvl-build/llama_cpp_python-0.3.22/vendor/llama.cpp
B=/opt/swarmx/rps-model/internvl-build/build

g++ -O2 -std=c++17 -I"$V/include" -I"$V/ggml/include" internvl_brain.cpp -o internvl_brain \
    "$B/llama/src/libllama.a" "$B/llama/ggml/src/libggml.a" -ldl \
    "$B/llama/ggml/src/libggml-cpu.a" "$B/llama/ggml/src/libggml-base.a" -lm -lpthread
echo "built $(pwd)/internvl_brain"
