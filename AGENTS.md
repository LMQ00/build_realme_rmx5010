# AGENTS

## 编译方式（强制）

本仓库的内核编译只允许以下两种方式，禁止直接在宿主机上裸跑构建脚本：

1. **CI/CD**：使用 `.github/workflows/Build_rmx5010.yml`（Actions → `Build_rmx5010` → Run workflow）构建，这是默认且权威的构建路径。
2. **Docker**：需要本地编译时，必须在 Docker 容器内执行完整的构建流程；宿主机只提供源码与产物目录，不安装、不调用内核工具链。

原因：CI 与 Docker 提供固定、可复现的工具链环境；宿主机环境差异会导致产物不可复现。

### CI/CD

- 在 Fork 后的仓库中触发 `Build_rmx5010`，输入参数见 README 的构建章节。
- 产物为 AnyKernel3 内核包与 LZ4KDS 模块，从 Actions artifact 或 Release 获取。

### Docker

- 容器镜像的内核工具链需与 CI 保持一致（具体版本以 `Build_rmx5010.yml` 为准），不要依赖宿主机已安装的 clang/make。
- 构建命令在容器内执行，源码与产物通过挂载目录交换。
- 不要在宿主机上直接执行构建脚本，也不要用宿主机工具链“补跑”容器内失败的步骤。
