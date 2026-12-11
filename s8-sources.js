/* 多行情源实时探测：只读取，不参与仓位计算。
 * 每个源独立超时、独立报错，绝不把失败伪装成成功。
 */
'use strict';

const SOURCES = [
    {
        id: 'tencent', name: '腾讯',
        referer: 'https://gu.qq.com/',
        secid: c => (c.startsWith('5') || c.startsWith('6') ? 'sh' : 'sz') + c,
        hosts: [
            'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=',
            'https://ifzq.gtimg.cn/appstock/app/fqkline/get?param=',
            'https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get?param='
        ]
    },
    {
        id: 'eastmoney', name: '东方财富',
        referer: 'https://quote.eastmoney.com/',
        secid: c => (c.startsWith('5') || c.startsWith('6') ? '1.' : '0.') + c,
        hosts: [
            'https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=',
            'https://82.push2his.eastmoney.com/api/qt/stock/kline/get?secid='
        ]
    },
    {
        id: 'sina', name: '新浪',
        referer: 'https://finance.sina.com.cn/',
        secid: c => (c.startsWith('5') || c.startsWith('6') ? 'sh' : 'sz') + c,
        hosts: [
            'https://quotes.sina.cn/cn/api/jsonp_v2.php/x/CN_MarketDataService.getKLineData?symbol=',
            'https://money.finance.sina.com.cn/quotes_service/api/jsonp_v2.php/x/CN_MarketDataService.getKLineData?symbol='
        ]
    }
];

/** 把 fetch 的底层原因展开，避免只显示无信息量的 fetch failed */
function describeError(e) {
    if (!e) return '未知错误';
    if (e.name === 'AbortError') return '连接超时(10s)';
    const parts = [String(e.message || e)];
    const c = e.cause;
    if (c) {
        const detail = [c.code, c.errno, c.syscall, c.hostname].filter(Boolean).join(' ');
        if (detail) parts.push('[' + detail + ']');
        else if (c.message) parts.push('[' + c.message + ']');
    }
    return parts.join(' ');
}

/** 依次尝试同一数据源的多个域名，每个域名最多重试 3 次（部分源会随机重置连接）；全部失败时汇总原因 */
async function tryHosts(hosts, fn) {
    const fails = [];
    for (const host of hosts) {
        let lastError = null;
        for (let i = 0; i < 3; i++) {
            try {
                return await fn(host);
            } catch (e) {
                lastError = e;
            }
        }
        const name = host.replace(/^https?:\/\//, '').split('/')[0].split('?')[0];
        fails.push(name + ' → ' + describeError(lastError));
    }
    throw new Error(fails.join('；'));
}

function ymd(d) {
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
}
function compact(d) { return ymd(d).replace(/-/g, ''); }

async function httpGet(url, timeoutMs, referer) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
        const res = await fetch(url, {
            signal: ctrl.signal,
            headers: {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36',
                'Referer': referer || 'https://gu.qq.com/'
            }
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return await res.text();
    } finally {
        clearTimeout(timer);
    }
}

function tailDatesFromRows(rows) {
    // rows: [{date, close}] 已按日期升序
    const valid = rows.filter(r => r.close != null && isFinite(Number(r.close)));
    if (!valid.length) return { latest: null, rows: 0 };
    return { latest: valid[valid.length - 1].date, rows: valid.length };
}

const probe = {
    async tencent(code) {
        const end = new Date();
        const start = new Date(end.getTime() - 12 * 86400000);
        const s = SOURCES[0];
        const query = s.secid(code) + ',day,' + ymd(start) + ',' + ymd(end) + ',12,qfq';
        return tryHosts(s.hosts, async host => {
            const text = await httpGet(host + query, 10000, s.referer);
            const json = JSON.parse(text);
            if (json.code !== 0) throw new Error('接口返回 code=' + json.code);
            const node = json.data && json.data[s.secid(code)];
            const raw = (node && (node.qfqday || node.day)) || [];
            const rows = raw.map(r => ({ date: r[0], close: Number(r[2]) }));
            if (!rows.length) throw new Error('返回为空');
            return tailDatesFromRows(rows);
        });
    },
    async eastmoney(code) {
        const end = compact(new Date());
        const start = compact(new Date(Date.now() - 12 * 86400000));
        const s = SOURCES[1];
        const query = s.secid(code) + '&fields1=f1,f2,f3&fields2=f51,f53&klt=101&fqt=1&beg=' + start + '&end=' + end;
        return tryHosts(s.hosts, async host => {
            const text = await httpGet(host + query, 10000, s.referer);
            const json = JSON.parse(text);
            const klines = json && json.data && json.data.klines;
            if (!klines || !klines.length) throw new Error('返回为空或被限流');
            const rows = klines.map(k => {
                const p = k.split(',');
                return { date: p[0], close: Number(p[1]) };
            });
            return tailDatesFromRows(rows);
        });
    },
    async sina(code) {
        const s = SOURCES[2];
        const query = s.secid(code) + '&scale=240&ma=no&datalen=12';
        return tryHosts(s.hosts, async host => {
            const text = await httpGet(host + query, 10000, s.referer);
            const m = text.match(/\((\[.*\])\)/s) || text.match(/=(\[.*\]);?/s);
            if (!m) throw new Error('返回格式无法解析');
            const arr = JSON.parse(m[1]);
            if (!arr.length) throw new Error('返回为空');
            const rows = arr.map(r => ({ date: r.day, close: Number(r.close) }));
            return tailDatesFromRows(rows);
        });
    }
};

let cache = { at: 0, payload: null };
let inflight = null;

async function probeAll(code) {
    const results = await Promise.all(SOURCES.map(async s => {
        const t0 = Date.now();
        try {
            const r = await probe[s.id](code);
            return {
                id: s.id, name: s.name, ok: true,
                latest_date: r.latest, rows: r.rows,
                latency_ms: Date.now() - t0, error: null
            };
        } catch (e) {
            return {
                id: s.id, name: s.name, ok: false,
                latest_date: null, rows: 0,
                latency_ms: Date.now() - t0,
                error: describeError(e)
            };
        }
    }));
    return results;
}

/** 带 30 秒缓存与并发去抖，避免网页轮询打爆外部接口 */
async function getSources(code, force) {
    const now = Date.now();
    if (!force && cache.payload && now - cache.at < 30000) return cache.payload;
    if (inflight) return inflight;
    inflight = (async () => {
        const sources = await probeAll(code || '513100');
        const payload = {
            code: code || '513100',
            checked_at: new Date().toISOString(),
            sources,
            ok_count: sources.filter(s => s.ok).length,
            latest_date: sources.reduce((a, s) => (s.ok && s.latest_date && s.latest_date > a ? s.latest_date : a), '')
        };
        cache = { at: Date.now(), payload };
        inflight = null;
        return payload;
    })().catch(e => { inflight = null; throw e; });
    return inflight;
}

module.exports = { getSources, SOURCES };
