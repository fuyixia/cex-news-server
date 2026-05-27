#!/usr/bin/env python3
"""CEX News Server — <5s refresh, 5 tweets w/ images per exchange."""

import json
import os
import subprocess
import datetime
import http.server
import time
import ssl
from concurrent.futures import ThreadPoolExecutor
from urllib.request import urlopen, Request

# Fix SSL cert issue on macOS
_ssl_ctx = ssl.create_default_context()
_ssl_ctx.check_hostname = False
_ssl_ctx.verify_mode = ssl.CERT_NONE

PORT = int(os.environ.get("PORT", 8000))

EXCHANGES = {
    "binance": {"handle": "binance", "name": "Binance", "avatar": "https://pbs.twimg.com/profile_images/1940131561103347712/f5y2qENu_200x200.jpg", "cg_spot": "binance", "cg_deriv": "binance_futures"},
    "bybit": {"handle": "Bybit_Official", "name": "Bybit", "avatar": "https://pbs.twimg.com/profile_images/1894706611538530304/w9AEcEL8_200x200.jpg", "cg_spot": "bybit_spot", "cg_deriv": "bybit"},
    "okx": {"handle": "okx", "name": "OKX", "avatar": "https://pbs.twimg.com/profile_images/1968722816154345472/vEj4j3o9_200x200.jpg", "cg_spot": "okex", "cg_deriv": "okex_swap"},
    "bitget": {"handle": "Bitget_zh", "name": "Bitget", "avatar": "https://pbs.twimg.com/profile_images/2013491278881673216/-pSIHjVv_200x200.jpg", "cg_spot": "bitget", "cg_deriv": "bitget_futures"},
    "wublock": {"handle": "wublockchain12", "name": "吴说区块链", "avatar": "https://pbs.twimg.com/profile_images/1763571513553543168/swT8lq9S_200x200.jpg"},
}

# Cache: refresh every 1 hour, keep last good data on failure
_vol_cache = {"data": None, "ts": 0}
_tweet_cache = {"data": None, "ts": 0}
_html_cache = {"html": None}
CACHE_TTL = 3600  # 1 hour


def fetch_url(url, timeout=10):
    try:
        req = Request(url)
        req.add_header("User-Agent", "cex-news/1.0")
        req.add_header("Accept", "application/json")
        return json.loads(urlopen(req, timeout=timeout, context=_ssl_ctx).read())
    except Exception as e:
        print(f"  ⚠️ {url.split('/')[-1]}: {e}")
        return None


def _sum_volume(tickers, field="quoteVolume"):
    """Sum 24h quote volume (USD) from a list of ticker dicts."""
    total = 0
    for t in tickers:
        try:
            total += float(t.get(field, 0) or 0)
        except (TypeError, ValueError):
            pass
    return total


def _curl_json(url, timeout=15):
    """Fetch JSON via curl subprocess (bypasses Python SSL/DNS issues)."""
    try:
        r = subprocess.run(["curl", "-s", "--max-time", str(timeout), url],
                           capture_output=True, text=True, timeout=timeout + 5)
        if r.returncode == 0 and r.stdout:
            return json.loads(r.stdout)
    except Exception:
        pass
    return None


def _fetch_binance_volumes():
    spot = _curl_json("https://api.binance.com/api/v3/ticker/24hr?type=MINI")
    spot_vol = 0
    if spot:
        for t in spot:
            if t["symbol"].endswith("USDT"):
                try:
                    spot_vol += float(t.get("quoteVolume", 0))
                except (TypeError, ValueError):
                    pass

    deriv = _curl_json("https://fapi.binance.com/fapi/v1/ticker/24hr")
    deriv_vol = 0
    if deriv:
        for t in deriv:
            try:
                deriv_vol += float(t.get("quoteVolume", 0))
            except (TypeError, ValueError):
                pass
    return spot_vol, deriv_vol


def _fetch_bybit_volumes():
    spot_data = fetch_url("https://api.bybit.com/v5/market/tickers?category=spot")
    spot_vol = 0
    if spot_data and "result" in spot_data:
        for t in spot_data["result"]["list"]:
            try:
                spot_vol += float(t.get("turnover24h", 0))
            except (TypeError, ValueError):
                pass

    deriv_data = fetch_url("https://api.bybit.com/v5/market/tickers?category=linear")
    deriv_vol = 0
    if deriv_data and "result" in deriv_data:
        for t in deriv_data["result"]["list"]:
            try:
                deriv_vol += float(t.get("turnover24h", 0))
            except (TypeError, ValueError):
                pass
    return spot_vol, deriv_vol


def _fetch_okx_volumes():
    spot_data = fetch_url("https://www.okx.com/api/v5/market/tickers?instType=SPOT")
    spot_vol = 0
    if spot_data and "data" in spot_data:
        for t in spot_data["data"]:
            if t.get("instId", "").endswith("-USDT"):
                try:
                    spot_vol += float(t.get("volCcy24h", 0))
                except (TypeError, ValueError):
                    pass

    deriv_data = fetch_url("https://www.okx.com/api/v5/market/tickers?instType=SWAP")
    deriv_vol = 0
    if deriv_data and "data" in deriv_data:
        for t in deriv_data["data"]:
            if t.get("instId", "").endswith("-USDT-SWAP"):
                try:
                    vol_base = float(t.get("volCcy24h", 0))
                    last = float(t.get("last", 0))
                    deriv_vol += vol_base * last
                except (TypeError, ValueError):
                    pass
    return spot_vol, deriv_vol


def _fetch_bitget_volumes():
    spot_data = fetch_url("https://api.bitget.com/api/v2/spot/market/tickers")
    spot_vol = 0
    if spot_data and "data" in spot_data:
        for t in spot_data["data"]:
            try:
                spot_vol += float(t.get("usdtVolume", 0))
            except (TypeError, ValueError):
                pass

    deriv_data = fetch_url("https://api.bitget.com/api/v2/mix/market/tickers?productType=USDT-FUTURES")
    deriv_vol = 0
    if deriv_data and "data" in deriv_data:
        for t in deriv_data["data"]:
            try:
                deriv_vol += float(t.get("quoteVolume", 0))
            except (TypeError, ValueError):
                pass
    return spot_vol, deriv_vol


def get_volumes():
    """Fetch 24h volumes directly from each exchange's public API (no CoinGecko)."""
    now = time.time()
    if _vol_cache["data"] and (now - _vol_cache["ts"]) < CACHE_TTL:
        return _vol_cache["data"]

    pool = ThreadPoolExecutor(max_workers=4)
    futures = {
        "binance": pool.submit(_fetch_binance_volumes),
        "bybit": pool.submit(_fetch_bybit_volumes),
        "okx": pool.submit(_fetch_okx_volumes),
        "bitget": pool.submit(_fetch_bitget_volumes),
    }

    volumes = {"btc_price": 1}
    any_valid = False
    for k, fut in futures.items():
        try:
            spot_usd, deriv_usd = fut.result(timeout=15)
            volumes[k] = {"spot_usd": spot_usd, "deriv_usd": deriv_usd}
            if spot_usd > 0:
                any_valid = True
        except Exception as e:
            print(f"  ⚠️ {k} volume fetch error: {e}")
            volumes[k] = {"spot_usd": 0, "deriv_usd": 0}

    pool.shutdown(wait=False)

    if any_valid:
        _vol_cache["data"] = volumes
        _vol_cache["ts"] = now
    return volumes


def fetch_all_tweets():
    """Fetch all timelines + media in one Node process."""
    try:
        r = subprocess.run(
            ["node", "/tmp/fetch_all.mjs"],
            capture_output=True, text=True, timeout=30
        )
        return json.loads(r.stdout)
    except:
        return {}


def filter_tweets(items):
    return items[:10]


def assign_tag(text):
    tl = text.lower()
    if any(k in tl for k in ["list", "上线", "launch"]): return ("新上线", "tag-blue")
    if any(k in tl for k in ["airdrop", "空投", "hodler"]): return ("空投活动", "tag-green")
    if any(k in tl for k in ["pre-ipo", "perpetual", "futures", "合约", "leverage", "杠杆", "index", "指数"]): return ("产品创新", "tag-orange")
    if any(k in tl for k in ["prize", "reward", "win", "奖", "活动", "rally", "battle", "pool", "campaign"]): return ("运营活动", "tag-green")
    if any(k in tl for k in ["ai", "agent"]): return ("产品创新", "tag-orange")
    return ("动态", "tag-blue")


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def fmt_vol(usd_vol):
    try:
        usd = float(usd_vol)
    except (TypeError, ValueError):
        return "$0"
    if usd <= 0:
        return "$0"
    if usd >= 1e9: return f"${usd/1e9:.2f}B"
    if usd >= 1e6: return f"${usd/1e6:.0f}M"
    return f"${usd:,.0f}"


def parse_date(s):
    try:
        dt = datetime.datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y")
        dt = dt.astimezone(datetime.timezone(datetime.timedelta(hours=8)))
        return dt.strftime("%m-%d %H:%M")
    except:
        return ""


def get_tweets():
    """Return cached tweets or fetch fresh if stale (1h TTL)."""
    now = time.time()
    if _tweet_cache["data"] and (now - _tweet_cache["ts"]) < CACHE_TTL:
        return _tweet_cache["data"]

    raw_data = fetch_all_tweets()
    # Check if we got valid data (not all empty)
    has_data = any(len(tweets) > 0 for tweets in raw_data.values())
    if has_data:
        handle_to_key = {ex["handle"]: k for k, ex in EXCHANGES.items()}
        filtered = {}
        for handle, tweets in raw_data.items():
            key = handle_to_key.get(handle, handle)
            filtered[key] = tweets
        _tweet_cache["data"] = filtered
        _tweet_cache["ts"] = now
        return filtered

    # Rate limited — return last good data
    return _tweet_cache["data"] or {}


_hot_pairs_cache = {"data": [], "ts": 0}
_ai_summary_cache = {"data": {}, "generating": False}
_translate_cache = {"data": {}, "generating": False}
_bg_pool = ThreadPoolExecutor(max_workers=2)

_coin_logos_cache = {"data": {}, "ts": 0}


def get_coin_logos():
    """Fetch all coin icon URLs from Bybit's official symbol_list API."""
    now = time.time()
    if _coin_logos_cache["data"] and (now - _coin_logos_cache["ts"]) < CACHE_TTL:
        return _coin_logos_cache["data"]

    data = fetch_url("https://api2.bybit.com/spot/api/basic/symbol_list")
    if not data or "result" not in data:
        return _coin_logos_cache["data"] or {}

    icon_map = {}
    for item in data["result"]:
        # Top-level token icons
        token_id = item.get("tokenId", "")
        icon_url = item.get("iconUrl", "")
        if token_id and icon_url:
            icon_map[token_id] = icon_url
        # Base token icons from trading pairs
        for pair in item.get("quoteTokenSymbols", []):
            base = pair.get("baseTokenId", "")
            icon = pair.get("iconUrl", "")
            if base and icon and base not in icon_map:
                icon_map[base] = icon

    if icon_map:
        _coin_logos_cache["data"] = icon_map
        _coin_logos_cache["ts"] = now
    return icon_map


def get_hot_pairs(n=10):
    """Fetch top N hot trading pairs from Bybit by 24h turnover."""
    now = time.time()
    if _hot_pairs_cache["data"] and (now - _hot_pairs_cache["ts"]) < CACHE_TTL:
        return _hot_pairs_cache["data"]

    data = fetch_url("https://api.bybit.com/v5/market/tickers?category=spot")
    if not data or "result" not in data:
        return _hot_pairs_cache["data"] or []

    tickers = data["result"]["list"]
    stablecoins = {"USDT", "USDC", "DAI", "BUSD", "TUSD", "FDUSD"}
    usdt_pairs = [
        t for t in tickers
        if t["symbol"].endswith("USDT")
        and t["symbol"].replace("USDT", "") not in stablecoins
        and float(t.get("turnover24h", 0)) > 1000000
    ]
    usdt_pairs.sort(key=lambda t: float(t.get("turnover24h", 0)), reverse=True)

    result = []
    for t in usdt_pairs[:n]:
        symbol = t["symbol"].replace("USDT", "")
        price = float(t["lastPrice"])
        pct = float(t.get("price24hPcnt", 0)) * 100
        if price >= 1000:
            price_str = f"${price:,.0f}"
        elif price >= 1:
            price_str = f"${price:.2f}"
        else:
            price_str = f"${price:.4f}"
        result.append({
            "symbol": symbol,
            "price": price_str,
            "pct": round(pct, 2),
        })

    if result:
        _hot_pairs_cache["data"] = result
        _hot_pairs_cache["ts"] = now
    return result


def _bg_ai_update(tweets_data):
    """Background AI summary generation."""
    _ai_summary_cache["generating"] = True
    result = _ai_summarize_all(tweets_data)
    if result:
        _ai_summary_cache["data"] = result
    _ai_summary_cache["generating"] = False

def do_refresh():
    start = time.time()

    pool = ThreadPoolExecutor(max_workers=4)
    vol_future = pool.submit(get_volumes)
    tweet_future = pool.submit(get_tweets)
    hot_future = pool.submit(get_hot_pairs)
    logo_future = pool.submit(get_coin_logos)

    filtered = tweet_future.result()
    volumes = vol_future.result()
    hot_pairs = hot_future.result()
    coin_logos = logo_future.result()
    pool.shutdown(wait=False)

    # Kick off AI summary + translation in background (non-blocking)
    _bg_pool.submit(_bg_ai_update, filtered)
    _bg_pool.submit(_bg_translate, filtered)

    elapsed = time.time() - start
    update_time = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    html = build_html(volumes, filtered, update_time, elapsed, hot_pairs, coin_logos)
    _html_cache["html"] = html
    print(f"✅ {elapsed:.1f}s")
    return html


def _ai_summarize_all(tweets_data):
    """Call Claude Haiku to generate one-sentence summary per platform (fast, ~3s)."""
    import re
    platform_texts = {}
    for key in ["binance", "bitget", "okx", "bybit", "wublock"]:
        tweets_list = tweets_data.get(key, [])
        texts = []
        for tw in tweets_list[:3]:
            t = tw.get("text", "")
            t = re.sub(r'https?://\S+', '', t).strip()
            if t:
                texts.append(t[:80])
        platform_texts[key] = "; ".join(texts) if texts else "无数据"

    prompt = "加密新闻编辑，为5个平台各写一句中文总结(20-40字)。只输出JSON {\"binance\":\"...\",\"bitget\":\"...\",\"okx\":\"...\",\"bybit\":\"...\",\"wublock\":\"...\"}。\n"
    for key, texts in platform_texts.items():
        prompt += f"{key}: {texts}\n"

    try:
        body = json.dumps({
            "model": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
            "max_tokens": 500,
            "messages": [{"role": "user", "content": prompt}]
        }).encode()
        req = Request("https://litellm-de.yijin.io/v1/chat/completions", data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", "Bearer sk-h4YkMdrnxqxbGBtJKRZRMg")
        resp = urlopen(req, timeout=15, context=_ssl_ctx)
        result = json.loads(resp.read())
        content = result["choices"][0]["message"]["content"]
        start = content.find("{")
        end = content.rfind("}") + 1
        if start >= 0 and end > start:
            return json.loads(content[start:end])
    except Exception as e:
        print(f"  ⚠️ AI summary: {e}")
    return {}


def _translate_tweets(tweets_data):
    """Translate English tweets to Chinese using Claude Haiku. Keeps company names."""
    import re
    all_texts = {}
    for key in ["binance", "bitget", "okx", "bybit", "wublock"]:
        for i, tw in enumerate(tweets_data.get(key, [])):
            text = tw.get("text", "")
            cleaned = re.sub(r'https?://\S+', '', text).strip()
            if cleaned and not _is_chinese(cleaned):
                all_texts[f"{key}_{i}"] = cleaned[:300]
    print(f"  🔤 translating {len(all_texts)} tweets...", flush=True)

    if not all_texts:
        return {}

    # Batch translate in chunks of 5
    results = {}
    items = list(all_texts.items())
    for chunk_start in range(0, len(items), 5):
        chunk = items[chunk_start:chunk_start+5]
        keys_list = [k for k, _ in chunk]
        texts_block = "\n".join(f"{k}: {v}" for k, v in chunk)
        prompt = f"将以下推文翻译为中文。保留公司名(Binance,Bitget,OKX,Bybit,Gate,Bitcoin,BTC,ETH等)不翻译。\n\n{texts_block}\n\n只输出合法JSON，格式: {{\"key\": \"翻译\"}}, key为: {keys_list}。翻译中不要包含双引号。"

        try:
            body = json.dumps({
                "model": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
                "max_tokens": 2000,
                "messages": [{"role": "user", "content": prompt}]
            }).encode()
            req = Request("https://litellm-de.yijin.io/v1/chat/completions", data=body, method="POST")
            req.add_header("Content-Type", "application/json")
            req.add_header("Authorization", "Bearer sk-h4YkMdrnxqxbGBtJKRZRMg")
            resp = urlopen(req, timeout=30, context=_ssl_ctx)
            result = json.loads(resp.read())
            content = result["choices"][0]["message"]["content"]
            start = content.find("{")
            end = content.rfind("}") + 1
            if start >= 0 and end > start:
                raw_json = content[start:end]
                try:
                    results.update(json.loads(raw_json))
                except json.JSONDecodeError as je:
                    print(f"  ⚠️ JSON parse fail: {je}", flush=True)
                    print(f"    raw[0:200]: {raw_json[:200]}", flush=True)
                    # Try line-by-line extraction
                    for line in raw_json.split("\n"):
                        m = re.search(r'"([a-z]+_\d+)"\s*:\s*"(.+)"', line)
                        if m:
                            results[m.group(1)] = m.group(2)
        except Exception as e:
            print(f"  ⚠️ translate chunk: {e}", flush=True)

    return results


def _is_chinese(text):
    """Check if text is predominantly Chinese."""
    cn_chars = sum(1 for c in text if '一' <= c <= '鿿')
    return cn_chars > len(text) * 0.3


def _bg_translate(tweets_data):
    _translate_cache["data"] = {}
    _translate_cache["generating"] = True
    result = _translate_tweets(tweets_data)
    if result:
        _translate_cache["data"] = result
    _translate_cache["generating"] = False


def build_html(volumes, tweets_data, update_time, elapsed, hot_pairs=None, coin_logos=None):
    coin_logos = coin_logos or {}

    summary = ""
    for key in ["binance", "bybit", "okx", "bitget"]:
        ex = EXCHANGES[key]
        v = volumes.get(key, {})
        spot = fmt_vol(v.get("spot_usd", 0))
        deriv = fmt_vol(v.get("deriv_usd", 0))
        summary += f'<div class="summary-card"><div class="card-header"><img src="{ex["avatar"]}" alt="{ex["name"]}"><span>{ex["name"]}</span></div><div class="stat-row"><span class="stat-label">Spot 24h</span><span class="stat-value">{spot}</span></div><div class="divider"></div><div class="stat-row"><span class="stat-label">Derivatives 24h</span><span class="stat-value">{deriv}</span></div></div>'

    # Hot pairs ticker
    ticker_items = ""
    if hot_pairs:
        for p in hot_pairs:
            pct = p["pct"]
            color = "#00b070" if pct >= 0 else "#eb3941"
            sign = "+" if pct >= 0 else ""
            sym = p["symbol"]
            logo_url = coin_logos.get(sym, "")
            logo_html = f'<img class="ticker-logo" src="{logo_url}">' if logo_url else ''
            ticker_items += f'<div class="ticker-item" data-symbol="{sym}">{logo_html}<span class="ticker-symbol">{sym}</span><span class="ticker-price">{p["price"]}</span><span class="ticker-pct" style="color:{color}">{sign}{pct:.2f}%</span></div>'
        ticker_items *= 2
    ticker_section = f'<div class="ticker-wrap"><div class="ticker-track">{ticker_items}</div></div>' if ticker_items else ""

    # Brief section with loading placeholder (filled by JS async)
    brief_items = ""
    for key in ["binance", "bitget", "okx", "bybit", "wublock"]:
        ex = EXCHANGES[key]
        brief_items += f'<div class="brief-item" id="brief-{key}"><img src="{ex["avatar"]}" alt="{ex["name"]}"><span class="brief-name">{ex["name"]}</span><span class="brief-text loading">生成中...</span></div>'
    brief_section = f'<div class="brief-section"><div class="brief-title">📋 最新动态速览</div>{brief_items}</div>'

    tab_btns = ""
    tab_contents = ""
    for i, key in enumerate(["binance", "bitget", "okx", "bybit", "wublock"]):
        ex = EXCHANGES[key]
        active = " active" if i == 0 else ""
        tab_btns += f'<button class="tab-btn{active}" data-tab="{key}"><img class="tab-logo" src="{ex["avatar"]}" alt="{ex["name"]}"> {ex["name"]}</button>'

        cards = ""
        for idx, tw in enumerate(tweets_data.get(key, [])):
            tid = tw.get("id", "")
            text = tw.get("text", "")
            handle = ex["handle"]
            date_str = parse_date(tw.get("createdAt", ""))
            media = tw.get("_media", "")
            tag_text, tag_class = assign_tag(text)
            content = esc(text[:300])

            if media:
                img = f'<div class="news-card-img"><img src="{media}" alt=""><div class="img-source"><span class="x-icon">𝕏</span> @{handle}</div></div>'
            else:
                img = f'<div class="news-card-img no-img"><img src="{ex["avatar"]}" alt="{ex["name"]}"><div class="img-source"><span class="x-icon">𝕏</span> @{handle}</div></div>'

            likes = tw.get("likeCount", 0) or 0
            replies = tw.get("replyCount", 0) or 0
            retweets = tw.get("retweetCount", 0) or 0
            stats = f'<span class="stat">💬 {replies}</span><span class="stat">🔁 {retweets}</span><span class="stat">❤️ {likes}</span>'
            cards += f'<a class="news-card" href="https://x.com/{handle}/status/{tid}" target="_blank">{img}<div class="news-card-body"><span class="news-card-tag {tag_class}">{tag_text}</span><p class="content" data-tid="{key}_{idx}">{content}</p><div class="news-card-footer"><span>📅 {date_str} · @{handle}</span><span class="engagement">{stats}</span></div></div></a>'

        tab_contents += f'<div class="tab-content{active}" id="tab-{key}"><div class="news-list">{cards}</div></div>'

    return f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>CEX Intelligence Brief</title>
<style>
*{{margin:0;padding:0;box-sizing:border-box}}
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'PingFang SC','Microsoft YaHei',sans-serif;background:#f7f8fa;color:#121214;line-height:1.6}}
.container{{max-width:1200px;margin:0 auto;padding:0 24px}}
.top-nav{{background:#fff;border-bottom:1px solid #eaecef;padding:14px 0;position:sticky;top:0;z-index:100}}
.nav-inner{{display:flex;align-items:center;justify-content:space-between;max-width:1200px;margin:0 auto;padding:0 24px}}
.nav-brand{{font-size:1.3em;font-weight:700;color:#121214}}
.nav-brand span{{background:linear-gradient(135deg,#f7931a,#ffd700);-webkit-background-clip:text;-webkit-text-fill-color:transparent;background-clip:text}}
.nav-date{{color:#81858c;font-size:0.9em}}
.hero{{padding:40px 0 30px}}.hero h1{{font-size:2em;font-weight:700;margin-bottom:8px}}.hero p{{color:#81858c;font-size:1.05em}}
.summary-row{{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin-bottom:32px}}
.summary-card{{background:#fff;border-radius:12px;padding:20px;border:1px solid #eaecef}}
.summary-card .card-header{{display:flex;align-items:center;gap:10px;margin-bottom:12px}}
.summary-card .card-header img{{width:28px;height:28px;border-radius:50%}}
.summary-card .card-header span{{font-size:0.95em;font-weight:600}}
.summary-card .stat-row{{display:flex;justify-content:space-between;align-items:center;padding:6px 0}}
.summary-card .stat-row .stat-label{{font-size:0.78em;color:#81858c}}
.summary-card .stat-row .stat-value{{font-size:0.88em;font-weight:600}}
.summary-card .divider{{height:1px;background:#eaecef;margin:4px 0}}
.ticker-wrap{{background:#fff;border-radius:12px;border:1px solid #eaecef;padding:14px 0;margin-bottom:20px;overflow:hidden;position:relative}}
.ticker-wrap::before,.ticker-wrap::after{{content:'';position:absolute;top:0;bottom:0;width:40px;z-index:2;pointer-events:none}}
.ticker-wrap::before{{left:0;background:linear-gradient(to right,#fff,transparent)}}
.ticker-wrap::after{{right:0;background:linear-gradient(to left,#fff,transparent)}}
.ticker-track{{display:flex;gap:32px;animation:tickerScroll 60s linear infinite;width:max-content}}
.ticker-track:hover{{animation-play-state:paused}}
.ticker-item{{display:flex;align-items:center;gap:8px;flex-shrink:0}}
.ticker-logo{{width:22px;height:22px;border-radius:50%;object-fit:cover}}
.ticker-symbol{{font-size:15px;font-weight:700;color:#121214}}
.ticker-price{{font-size:15px;color:#2c2e33;font-variant-numeric:tabular-nums}}
.ticker-pct{{font-size:14px;font-weight:600;font-variant-numeric:tabular-nums}}
@keyframes tickerScroll{{0%{{transform:translateX(0)}}100%{{transform:translateX(-50%)}}}}
.brief-section{{background:#fff;border-radius:12px;border:1px solid #eaecef;padding:20px 24px;margin-bottom:20px}}
.brief-title{{font-size:15px;font-weight:600;color:#121214;margin-bottom:14px}}
.brief-item{{display:flex;align-items:center;gap:10px;padding:8px 0;border-bottom:1px solid #f2f3f5}}
.brief-item:last-child{{border-bottom:none}}
.brief-item img{{width:22px;height:22px;border-radius:50%;flex-shrink:0}}
.brief-name{{font-size:16px;font-weight:600;color:#121214;min-width:70px;flex-shrink:0}}
.brief-text{{font-size:16px;color:#555;line-height:1.6;transition:opacity .3s}}
.brief-text.loading{{color:#adb1b8;animation:pulse 1.5s ease-in-out infinite}}
@keyframes pulse{{0%,100%{{opacity:1}}50%{{opacity:.4}}}}
.tabs-wrapper{{margin-bottom:40px}}
.tabs-header{{display:flex;align-items:center;padding:0 24px;position:sticky;top:49px;background:#fff;z-index:99;border-radius:16px 16px 0 0;border:1px solid #eaecef;border-bottom:1px solid #eaecef}}
.lang-toggle{{margin-left:auto;display:flex;background:#f5f6f7;border-radius:8px;padding:3px;gap:2px}}
.lang-btn{{border:none;background:none;padding:6px 14px;font-size:.82em;font-weight:600;color:#81858c;border-radius:6px;cursor:pointer;transition:all .2s}}
.lang-btn.active{{background:#fff;color:#121214;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
.tabs-container{{background:#fff;border-radius:0 0 16px 16px;border:1px solid #eaecef;border-top:none;overflow:hidden}}
.tab-btn{{padding:16px 24px;font-size:1em;font-weight:600;color:#81858c;cursor:pointer;border:none;background:none;position:relative;transition:color .2s;display:flex;align-items:center;gap:8px}}
.tab-btn:hover{{color:#121214}}.tab-btn.active{{color:#121214}}
.tab-btn.active::after{{content:'';position:absolute;bottom:0;left:24px;right:24px;height:3px;background:#f7931a;border-radius:3px 3px 0 0}}
.tab-logo{{width:28px;height:28px;border-radius:50%;object-fit:cover}}
.tab-content{{display:none;padding:24px}}.tab-content.active{{display:block}}
.news-list{{display:flex;flex-direction:column;gap:16px}}
.news-card{{display:grid;grid-template-columns:320px 1fr;background:#fff;border-radius:12px;overflow:hidden;border:1px solid #eaecef;transition:box-shadow .2s,transform .15s;text-decoration:none;color:inherit;cursor:pointer}}
.news-card:hover{{box-shadow:0 6px 20px rgba(0,0,0,.07);transform:translateY(-1px)}}.news-card:visited{{color:inherit}}
.news-card-img{{position:relative;width:320px;height:180px;overflow:hidden;background:#1a1d23;flex-shrink:0}}
.news-card-img img{{width:100%;height:100%;object-fit:contain;display:block}}
.news-card-img .img-source{{position:absolute;top:8px;right:8px;background:rgba(255,255,255,.92);color:#121214;padding:2px 7px;border-radius:4px;font-size:.68em;font-weight:600;display:flex;align-items:center;gap:3px}}
.x-icon{{font-weight:800;font-size:10px}}
.news-card-img.no-img{{display:flex;align-items:center;justify-content:center;background:#f7f8fa}}
.news-card-img.no-img img{{width:80px;height:80px;border-radius:50%;object-fit:cover}}
.news-card-body{{padding:20px 24px;display:flex;flex-direction:column;justify-content:center}}
.news-card-tag{{display:inline-block;padding:3px 10px;border-radius:4px;font-size:.75em;font-weight:600;margin-bottom:8px;width:fit-content}}
.tag-orange{{background:#fff8e6;color:#f7931a}}.tag-blue{{background:#e8f4fd;color:#1e80ff}}.tag-green{{background:#e6fff5;color:#00b070}}
.news-card-body .content{{font-size:16px;color:#2c2e33;line-height:1.9;letter-spacing:0.3px;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}}
.news-card-footer{{margin-top:12px;font-size:.78em;color:#adb1b8;display:flex;justify-content:space-between;align-items:center}}
.news-card-footer .engagement{{display:flex;gap:12px}}
.news-card-footer .stat{{color:#adb1b8}}
footer{{text-align:center;padding:40px 24px;color:#adb1b8;font-size:.85em}}
@media(max-width:768px){{.summary-row{{grid-template-columns:repeat(2,1fr)}}.news-card{{grid-template-columns:1fr}}.news-card-img{{width:100%;height:200px}}.tabs-header{{overflow-x:auto;padding:0 12px}}.tab-btn{{padding:14px 16px;white-space:nowrap}}}}
</style>
</head>
<body>
<nav class="top-nav"><div class="nav-inner"><div class="nav-brand"><span>CEX</span>&nbsp;Intelligence Brief</div><div class="nav-date">最近更新: {update_time}</div></div></nav>
<div class="container">
<div class="hero"><h1>交易所重要动态</h1><p>覆盖 Binance、Bitget、OKX、Bybit、吴说区块链 官方推特最新动态</p></div>
<div class="summary-row">{summary}</div>
{ticker_section}
{brief_section}
<div class="tabs-wrapper"><div class="tabs-header">{tab_btns}<div class="lang-toggle"><button class="lang-btn active" data-lang="default">Default</button><button class="lang-btn" data-lang="cn">CN</button></div></div><div class="tabs-container">{tab_contents}</div></div>
</div>
<footer><p>数据来源: @binance · @Bitget_zh · @okx · @Bybit_Official · @wublockchain12 + CoinGecko</p><p style="margin-top:6px;color:#c0c4cc">本报告仅供信息参考，不构成任何投资建议</p></footer>
<script>
(function(){{
  const tabs=document.querySelectorAll('.tab-btn');
  const contents=document.querySelectorAll('.tab-content');
  function activate(tab){{tabs.forEach(x=>x.classList.remove('active'));contents.forEach(x=>x.classList.remove('active'));tab.classList.add('active');document.getElementById('tab-'+tab.dataset.tab).classList.add('active');localStorage.setItem('cex_active_tab',tab.dataset.tab);}}
  tabs.forEach(b=>b.addEventListener('click',()=>activate(b)));
  const saved=localStorage.getItem('cex_active_tab');
  if(saved){{const t=[...tabs].find(b=>b.dataset.tab===saved);if(t)activate(t);}}
}})();
(function(){{
  function loadSummary(){{
    fetch('/api/summary').then(r=>r.json()).then(data=>{{
      if(data.ready){{
        ['binance','bitget','okx','bybit','wublock'].forEach(k=>{{
          const el=document.querySelector('#brief-'+k+' .brief-text');
          if(el&&data.summaries[k]){{el.textContent=data.summaries[k];el.classList.remove('loading');}}
        }});
      }} else {{
        setTimeout(loadSummary, 2000);
      }}
    }}).catch(()=>setTimeout(loadSummary, 3000));
  }}
  loadSummary();
}})();
(function(){{
  let translations=null;
  let currentLang=localStorage.getItem('cex_lang')||'default';
  const btns=document.querySelectorAll('.lang-btn');
  const allContent=document.querySelectorAll('p.content[data-tid]');
  const originals={{}};
  allContent.forEach(el=>{{originals[el.dataset.tid]=el.textContent;}});

  function applyLang(lang){{
    currentLang=lang;
    localStorage.setItem('cex_lang',lang);
    btns.forEach(b=>b.classList.toggle('active',b.dataset.lang===lang));
    if(lang==='default'){{
      allContent.forEach(el=>{{el.textContent=originals[el.dataset.tid]||el.textContent;}});
    }} else if(translations){{
      allContent.forEach(el=>{{
        const t=translations[el.dataset.tid];
        if(t)el.textContent=t;
      }});
    }} else {{
      loadTranslations();
    }}
  }}

  function loadTranslations(){{
    fetch('/api/translate').then(r=>r.json()).then(data=>{{
      if(data.ready){{
        translations=data.translations;
        if(currentLang==='cn'){{
          allContent.forEach(el=>{{
            const t=translations[el.dataset.tid];
            if(t)el.textContent=t;
          }});
        }}
      }} else {{
        setTimeout(loadTranslations, 2000);
      }}
    }}).catch(()=>setTimeout(loadTranslations, 3000));
  }}

  btns.forEach(b=>b.addEventListener('click',()=>applyLang(b.dataset.lang)));
  if(currentLang==='cn')loadTranslations();
}})();
(function(){{
  // Bybit WebSocket real-time ticker
  const symbols=[...document.querySelectorAll('.ticker-item[data-symbol]')].map(el=>el.dataset.symbol);
  const uniqueSyms=[...new Set(symbols)];
  let ws;
  function connectWS(){{
    ws=new WebSocket('wss://stream.bybit.com/v5/public/spot');
    ws.onopen=()=>{{
      const args=uniqueSyms.map(s=>'tickers.'+s+'USDT');
      ws.send(JSON.stringify({{op:'subscribe',args}}));
    }};
    ws.onmessage=(e)=>{{
      const msg=JSON.parse(e.data);
      if(!msg.data||!msg.topic)return;
      const d=msg.data;
      const sym=d.symbol.replace('USDT','');
      const price=parseFloat(d.lastPrice);
      const pct=parseFloat(d.price24hPcnt)*100;
      let ps;
      if(price>=1000)ps='$'+price.toLocaleString('en-US',{{maximumFractionDigits:0}});
      else if(price>=1)ps='$'+price.toFixed(2);
      else ps='$'+price.toFixed(4);
      const sign=pct>=0?'+':'';
      const color=pct>=0?'#00b070':'#eb3941';
      document.querySelectorAll(`.ticker-item[data-symbol="${{sym}}"]`).forEach(el=>{{
        el.querySelector('.ticker-price').textContent=ps;
        const pctEl=el.querySelector('.ticker-pct');
        pctEl.textContent=sign+pct.toFixed(2)+'%';
        pctEl.style.color=color;
      }});
    }};
    ws.onclose=()=>setTimeout(connectWS,3000);
    ws.onerror=()=>ws.close();
  }}
  connectWS();
}})();
</script>
</body></html>'''


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/" or self.path == "/index.html":
            # Serve cached HTML if within TTL, otherwise refresh
            now = time.time()
            if (_html_cache["html"]
                and _vol_cache["data"] and (now - _vol_cache["ts"]) < CACHE_TTL
                and _tweet_cache["data"] and (now - _tweet_cache["ts"]) < CACHE_TTL):
                html = _html_cache["html"]
                print("⚡ cache hit")
            else:
                html = do_refresh()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(html.encode("utf-8"))
        elif self.path == "/refresh":
            # Force refresh regardless of cache
            _vol_cache["ts"] = 0
            _tweet_cache["ts"] = 0
            html = do_refresh()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html.encode("utf-8"))
        elif self.path == "/api/summary":
            data = _ai_summary_cache["data"]
            ready = bool(data) and not _ai_summary_cache["generating"]
            resp = json.dumps({"ready": ready, "summaries": data}, ensure_ascii=False)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(resp.encode("utf-8"))
        elif self.path == "/api/translate":
            data = _translate_cache["data"]
            ready = bool(data) and not _translate_cache["generating"]
            resp = json.dumps({"ready": ready, "translations": data}, ensure_ascii=False)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(resp.encode("utf-8"))
        elif self.path == "/api/ticker":
            # Real-time ticker from Bybit (no cache, always fresh)
            ticker_data = fetch_url("https://api.bybit.com/v5/market/tickers?category=spot")
            pairs = []
            if ticker_data and "result" in ticker_data:
                tickers = ticker_data["result"]["list"]
                stables = {"USDT", "USDC", "DAI", "BUSD", "TUSD", "FDUSD"}
                usdt = [t for t in tickers if t["symbol"].endswith("USDT") and t["symbol"].replace("USDT","") not in stables and float(t.get("turnover24h",0)) > 1000000]
                usdt.sort(key=lambda t: float(t.get("turnover24h",0)), reverse=True)
                for t in usdt[:10]:
                    sym = t["symbol"].replace("USDT","")
                    price = float(t["lastPrice"])
                    pct = float(t.get("price24hPcnt",0)) * 100
                    if price >= 1000: ps = f"${price:,.0f}"
                    elif price >= 1: ps = f"${price:.2f}"
                    else: ps = f"${price:.4f}"
                    pairs.append({"symbol": sym, "price": ps, "pct": round(pct, 2)})
            resp = json.dumps(pairs, ensure_ascii=False)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(resp.encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    print(f"🚀 CEX News → http://0.0.0.0:{PORT}")
    print("   刷新即拉最新数据\n")
    import socketserver
    socketserver.TCPServer.allow_reuse_address = True
    server = http.server.HTTPServer(("0.0.0.0", PORT), Handler)
    server.allow_reuse_address = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n🛑 停止")
