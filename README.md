# CEX News Server

交易所动态聚合页面，覆盖 Binance、Bitget、OKX、Bybit、吴说区块链。

## 功能

- 实时 24h 交易量（Spot + Derivatives）
- 热门交易对行情（Bybit WebSocket 实时更新）
- 各平台官方推特最新动态
- AI 智能摘要 + 中文翻译

## 本地运行

```bash
python3 cex_news_server.py
# 访问 http://localhost:8000
```

## 依赖

- Python 3.11+（仅标准库）
- Node.js（用于 fetch_all.mjs 抓取推特）

## 注意

推特抓取依赖 `/tmp/fetch_all.mjs`，需单独部署。
