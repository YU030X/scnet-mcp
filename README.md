# scnet-mcp

轻量级 [MCP](https://modelcontextprotocol.io/) 服务器与命令行工具，封装 SCNet（国家超算互联网）OpenAPI 2.0 的 **Notebook 生命周期能力**：查询算力中心、列出实例、查看状态、启动、停止、等待状态。

A lightweight MCP server and CLI wrapping the SCNet OpenAPI 2.0 Notebook endpoints
that our workflow actually uses: centre discovery, listing, status, start, stop and
status polling. No database, no policy engine, no unverified stubs.

---

## 快速开始 / Quick start

```powershell
uvx --from git+https://github.com/<your-username>/scnet-mcp scnet-mcp list
```

本地开发 / from a checkout:

```powershell
uv sync
uv run scnet-mcp list
```

## 功能 / Features

| 工具 / Tool | 说明 / Description |
| --- | --- |
| `list_centers` | 列出有权限的算力中心及其已启用的 AI 区 URL（cluster、aiUrls、zoneCount）。 |
| `list_notebooks` | 遍历所有已启用 AI 区列出 Notebook，自动剔除 `sshPassword` 等敏感字段。 |
| `get_notebook_status(notebook_id?)` | 查询单个 Notebook 详情与状态；`notebook_id` 省略时回退到 `SCNET_NOTEBOOK_ID`。 |
| `start_notebook(notebook_id?, wait?, timeout?, interval?)` | 启动 Notebook，按“区域 AI → 区域 AC → 平台网关”顺序重试，可等待至 `Running`。 |
| `stop_notebook(notebook_id?, save_env?, wait?, timeout?, interval?)` | 停止 Notebook，按“区域 AC → 区域 AI → 平台网关”顺序重试，可等待至 `Terminated`。 |
| `wait_notebook_status(target_status, ...)` | 轮询直到状态为 `Running` 或 `Terminated`，超时抛出 `SCNetTimeoutError`。 |

设计约束：

- 凭据默认从 `~/.scnet-mcp/.config` 读取（首次运行自动生成模板），也可通过环境变量覆盖；日志与返回值中不出现 `sshPassword`、token、AK/SK。
- AK/SK 使用符合 SCNet OpenAPI 2.0 规范的 HMAC-SHA256 签名（键排序、紧凑 JSON）。
- 令牌与 AI 端点在内存中做 TTL 缓存，鉴权失败时自动失效并重试一次。

## 安装 / Installation

需要 Python ≥ 3.11（开发环境使用 3.12）与 [uv](https://docs.astral.sh/uv/)。

```powershell
git clone https://github.com/<your-username>/scnet-mcp; cd scnet-mcp; uv sync
```

一次性运行（免安装）/ run without installing:

```powershell
uvx --from git+https://github.com/<your-username>/scnet-mcp scnet-mcp list
```

## MCP 客户端配置 / MCP client configuration

服务器默认使用 STDIO 传输，运行 `scnet-mcp`（无子命令）即启动 MCP 服务器。

### Claude Code

```powershell
claude mcp add scnet --scope user --env SCNET_USERNAME=your-name --env SCNET_ACCESS_KEY=your-ak --env SCNET_SECRET_KEY=your-sk -- uv run --directory /path/to/scnet-mcp scnet-mcp serve
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.scnet]
command = "uv"
args = ["run", "--directory", "/path/to/scnet-mcp", "scnet-mcp", "serve"]
env = { SCNET_USERNAME = "your-name", SCNET_ACCESS_KEY = "your-ak", SCNET_SECRET_KEY = "your-sk", SCNET_NOTEBOOK_ID = "optional-notebook-id" }
```

### Cursor (`~/.cursor/mcp.json` 或项目内 `.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "scnet": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/scnet-mcp", "scnet-mcp", "serve"],
      "env": {
        "SCNET_USERNAME": "your-name",
        "SCNET_ACCESS_KEY": "your-ak",
        "SCNET_SECRET_KEY": "your-sk",
        "SCNET_NOTEBOOK_ID": "optional-notebook-id"
      }
    }
  }
}
```

推荐直接把凭据填进 `~/.scnet-mcp/.config`（首次运行自动创建模板），MCP 客户端配置中就无需再明文写密钥；也可通过 `SCNET_CONFIG_FILE` 指定自定义路径。

## 命令行 / CLI usage

```powershell
scnet-mcp                       # 启动 MCP STDIO 服务器（等同 serve）
scnet-mcp centers               # 列出算力中心与启用的 AI 区
scnet-mcp list                  # 列出所有 Notebook
scnet-mcp status --notebook-id <id>
scnet-mcp start --notebook-id <id> --wait --timeout 300 --interval 10
scnet-mcp stop --notebook-id <id> --save-env --wait
scnet-mcp wait-running --notebook-id <id> --timeout 600
scnet-mcp wait-stopped --notebook-id <id> --timeout 180
```

输出为 JSON（`cluster` 字段标明所属算力中心）。

## 环境变量 / Environment variables

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `SCNET_USERNAME` | 是 | SCNet 用户名。 |
| `SCNET_ACCESS_KEY` | 是 | Access Key。 |
| `SCNET_SECRET_KEY` | 是 | Secret Key（仅用于本地签名）。 |
| `SCNET_NOTEBOOK_ID` | 否 | 默认 Notebook id，供省略 `notebook_id` 的调用使用。 |
| `SCNET_CONFIG_FILE` | 否 | 自定义配置文件路径，默认 `~/.scnet-mcp/.config`（首次运行自动生成模板）。 |
| `SCNET_REQUEST_TIMEOUT` | 否 | HTTP 超时秒数，默认 `20`。 |
| `SCNET_TOKEN_TTL` | 否 | 令牌缓存秒数，默认 `600`。 |
| `SCNET_DISCOVERY_TTL` | 否 | 中心/端点缓存秒数，默认 `600`。 |

首次运行会自动在用户目录创建 `~/.scnet-mcp/.config` 模板，填入凭据即可（也可参考 `.env.example`）；环境变量优先级高于配置文件。

## 开发与测试 / Development

```powershell
uv run ruff check src tests
uv run pytest -v
```

结构：

```text
src/scnet_mcp/
  config.py   # pydantic-settings 读取 SCNET_* 与环境文件
  client.py   # 签名、令牌/端点缓存、6 个异步 API、敏感字段剔除
  server.py   # FastMCP("scnet-mcp")，6 个工具
  cli.py      # argparse：serve + 一次性命令
tests/
  test_client.py
  test_server.py
```

## 许可证 / License

[MIT](LICENSE)
