# P0 模型、接入点和费用计划

核实日期 2026-12-01。下表是官方公开目录的候选。DeepSeek 采用 CNY 定价，百炼采用华北 2（北京）标准实时推理定价。账户的服务开通、地域、配额、免费额度及实际返回都待真实连通测试。

| 候选 ID | 评测用途 | 公开能力 | 输入 / 输出 / 隐式缓存命中，CNY 每百万 Token |
|---|---|---|---|
| `deepseek-flash` | DeepSeek 低成本候选 | 约 1M 上下文，文本/视觉，思考开关，Chat JSON Object | 高峰 2 / 8 / 0.04，空闲 1 / 4 / 0.02 |
| `deepseek-v4-pro` | DeepSeek 高质量候选 | 约 1M 上下文，文本，思考开关，Chat JSON Object | 高峰 9 / 27 / 0.30，空闲 4.5 / 13.5 / 0.15 |
| `qwen3.7-flash` | 百炼低成本候选 | 约 1M 上下文，文本，思考开关，结构化输出 | ≤32K 0.2 / 0.8 / 0.04，≤256K 0.6 / 2.4 / 0.12，≤1M 1.2 / 4.8 / 0.24 |
| `qwen4-max` | 百炼高质量候选 | 约 1M 上下文，文本/视觉，思考开关，Chat JSON Object / JSON Schema | 10 / 30 / 见官方缓存表，当前账本缺价格时按未命中上界 |

官方来源。 [DeepSeek CNY 定价](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/) · [DeepSeek Chat](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/) · [百炼北京价与地域价](https://help.aliyun.com/zh/model-studio/model-pricing) · [Qwen3.7 Flash](https://help.aliyun.com/zh/model-studio/qwen3-7-flash) · [Qwen4 Max](https://help.aliyun.com/zh/model-studio/qwen4-max) · [百炼 JSON 模式](https://help.aliyun.com/zh/model-studio/qwen-structured-output)

## 接入

- DeepSeek Chat 基础地址 `https://api.deepseek.com`，拼接 `/chat/completions`。账户目录可查询 `GET /models`。 [官方模型目录](https://api-docs.deepseek.com/zh-cn/api/list-models/)
- 百炼北京基础地址 `https://dashscope.aliyuncs.com/compatible-mode/v1`。可使用北京专属域名 `https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`。其他地域使用相应 Key、地址与价格；新加坡旧地址为 `https://dashscope-intl.aliyuncs.com/compatible-mode/v1`，新加坡专属域名用 `ap-southeast-1.maas.aliyuncs.com`。 [官方地址总览](https://help.aliyun.com/zh/model-studio/base-url) · [地域与部署范围](https://help.aliyun.com/zh/model-studio/regions/) · [百炼 Chat API](https://help.aliyun.com/zh/model-studio/qwen-api-via-openai-chat-completions)
- 各候选使用普通无状态 Chat Completions。默认关闭思考，结构化案例使用 JSON Object 和本地校验。统一正文上限 512，连通上限 32，阶段摘要上限 256。请求不启用批处理和显式缓存。当前价格文件把 DeepSeek 可能的高峰和节假日边界按高峰上界记账。 [DeepSeek 思考模式](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/) · [百炼缓存计费](https://help.aliyun.com/zh/model-studio/context-cache)

## 尚待批准的真实费用

| 阶段 | 首发次数 | 典型用量估算 | 首发预留上界 | 每次都再遇一次 429 的预算预留上界 |
|---|---:|---:|---:|---:|
| 四候选连通与筛选 | 52 | ¥0.424 | ¥1.535 | ¥3.070 |
| 七天费用演算示例，两款低价候选组成四种路由 | 264 | ¥0.691 | ¥2.960 | ¥5.920 |

筛选按典型输入 900、输出 220 Token，预留按每次最多 4,096 输入和 512 输出估算，连通和摘要采用各自较低上限。七天按典型输入 1,500，预留输入最多 8,192。两种估算均使用未命中价、高峰表和零免费额度，覆盖各套件的实际调用封顶。首轮可沿用 ¥5 的拟议总上限。长线示例只演示费率，入围组合和该阶段预算需在看到真实筛选后确定。

预留按文本 UTF-8 长度加固定协议余量估算，账本以每次供应商实际返回校对。用量缺失继续占用预留值，429 重试单独登记。若供应商返回用量超过预留，停止下一次请求并保留差异。账户实际扣费、海外账户币种、折扣与供应商内部 Token 口径待真实阶段核对。
