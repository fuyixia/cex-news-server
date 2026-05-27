// All-in-one: fetch timelines + media in a single Node process
const _timeout = setTimeout(() => process.exit(0), 25000);
_timeout.unref();

import { readFileSync } from 'fs';
import { join } from 'path';
import { homedir } from 'os';

// Support configurable xreach-cli path via env var
// Default: Amazon Linux 2023 npm global path
const XREACH_PATH = process.env.XREACH_CLI_PATH || '/usr/lib/node_modules/xreach-cli/dist/lib/client/index.js';
const SESSION_PATH = process.env.XFETCH_SESSION_PATH || join(homedir(), '.config', 'xfetch', 'session.json');

let XClient;
try {
  const mod = await import(XREACH_PATH);
  XClient = mod.XClient;
} catch (e) {
  console.error('Failed to load xreach-cli:', e.message);
  console.log(JSON.stringify({}));
  process.exit(0);
}

let session;
try {
  session = JSON.parse(readFileSync(SESSION_PATH, 'utf-8'));
} catch (e) {
  console.error('Failed to load session:', e.message);
  console.log(JSON.stringify({}));
  process.exit(0);
}

const client = new XClient(session, { delayMs: 0, jitterMs: 0 });

const handles = ['binance', 'Bitget_zh', 'okx', 'Bybit_Official', 'wublockchain12'];

// Phase 1: getUserTweets (returns media inline)
const timelines = await Promise.all(handles.map(async (handle) => {
  try {
    const user = await client.getUser(handle);
    const result = await client.getUserTweets(user.restId, 40);
    const tweets = result.items || [];
    return { handle, tweets };
  } catch (e) {
    return { handle, tweets: [] };
  }
}));

// Filter, sort, take top 10
const allTweets = {};

for (const { handle, tweets } of timelines) {
  const filtered = tweets.filter(t => {
    if (t.isRetweet || t.isReply) return false;
    return (t.text || '').length >= 10;
  })
  .sort((a, b) => {
    const da = new Date(a.createdAt || 0).getTime();
    const db = new Date(b.createdAt || 0).getTime();
    return db - da;
  })
  .slice(0, 10);

  allTweets[handle] = filtered;
}

// Phase 2: For accounts with < 10 tweets, supplement with search
for (const handle of handles) {
  if ((allTweets[handle] || []).length < 10) {
    try {
      const searchResults = await client.search(`from:${handle}`, 20);
      const searchTweets = searchResults.items || searchResults.tweets || [];
      const existingIds = new Set((allTweets[handle] || []).map(t => t.id));

      const extras = searchTweets.filter(t => {
        if (existingIds.has(t.id)) return false;
        if (t.isRetweet || t.isReply) return false;
        return (t.text || '').length >= 10;
      });

      const combined = [...(allTweets[handle] || []), ...extras];
      combined.sort((a, b) => {
        const da = new Date(a.createdAt || 0).getTime();
        const db = new Date(b.createdAt || 0).getTime();
        return db - da;
      });
      allTweets[handle] = combined.slice(0, 10);

      // Fetch media for search tweets that don't have it
      const needMedia = allTweets[handle].filter(t => !t.media || t.media.length === 0);
      const mediaFetches = needMedia.slice(0, 10).map(async (t) => {
        try {
          const full = await client.getTweet(t.id);
          if (full && full.media && full.media.length > 0) {
            t.media = full.media;
          }
        } catch (e) {}
      });
      await Promise.all(mediaFetches);
    } catch (e) {}
  }
}

// Set _media field
for (const handle of handles) {
  for (const t of allTweets[handle] || []) {
    t._media = (t.media && t.media.length > 0) ? t.media[0].url || '' : '';
  }
}

console.log(JSON.stringify(allTweets));
