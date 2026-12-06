// 2026-11-29: TikTok captions lowercased names ("sjonlee ha", "petra fagerström", "wwd") and YouTube tags said
// "fashion 2025". Two safety nets, run after the caption writer:
//  1) every proper name from the script gets its capitals back (never inside #hashtags, @handles or URLs);
//  2) in YouTube tags and the YouTube title, a year that is not in the story becomes the current year.
const capFix = (() => {
  const src = String(p.voiceover || '') + '\n' + String(p.slidesText || '');
  // 12-06: hints are whole WORDS from creator names and single-name hashtags (#Stadion, #Vaquera) only. The Title-Cased title and
  // substring matching made ordinary sentence-start words look like names ("into Soft black leather", "Latex, Crochet & ...").
  const hintWords = new Set(((p.creators || []).map(c => String(c.name || '')).join(' ') + ' ' +
    (p.hashtags || []).map(h => String(h).replace(/^#/, '')).filter(h => /^\p{Lu}[\p{Ll}\p{N}]*$/u.test(h)).join(' '))
    .toLowerCase().split(/[^\p{L}\p{N}]+/u).filter(Boolean));
  const STOP = new Set(['the', 'a', 'an', 'this', 'that', 'these', 'those', 'it', 'its', 'in', 'on', 'at', 'for', 'and', 'but', 'or',
    'so', 'now', 'then', 'with', 'from', 'by', 'of', 'to', 'who', 'what', 'why', 'how', 'when', 'where', 'he', 'she', 'they', 'we',
    'you', 'i', 'his', 'her', 'their', 'our', 'your', 'is', 'was', 'just', 'one', 'two', 'three', 'new', 'next', 'not', 'meet',
    'wear', 'buy', 'cop', 'send', 'genius', 'every', 'after', 'before', 'inside', 'here', 'there']);
  const isCap = (w) => /^\p{Lu}/u.test(w);
  const acronym = (w) => /^\p{Lu}{3,}$/u.test(w);
  const names = new Set();
  for (const sen of src.split(/(?<=[.!?\n])\s+/u)) {
    const toks = [...sen.matchAll(/[\p{L}\p{N}][\p{L}\p{N}'’&-]*/gu)];
    let i = 0;
    while (i < toks.length) {
      if (!isCap(toks[i][0])) { i++; continue; }
      let j = i;   // a run of Capitalised words separated only by spaces
      while (j + 1 < toks.length && isCap(toks[j + 1][0]) && /^\s+$/.test(sen.slice(toks[j].index + toks[j][0].length, toks[j + 1].index))) j++;
      let run = toks.slice(i, j + 1).map(t => t[0]);
      const atStart = i === 0;
      while (run.length && STOP.has(run[0].toLowerCase())) run.shift();
      if (run.length >= 2) names.add(run.join(' '));
      else if (run.length === 1) {
        const w = run[0];
        if (acronym(w) || /\p{Ll}\p{Lu}/u.test(w) || (!atStart && w.length >= 3) || (w.length >= 3 && hintWords.has(w.toLowerCase())))
          if (!STOP.has(w.toLowerCase())) names.add(w);
      }
      i = j + 1;
    }
  }
  const esc = (x) => x.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const list = [...names].sort((a, b) => b.length - a.length);
  const fixNames = (t) => {
    let out = String(t || '');
    for (const n of list) {
      const re = new RegExp('(?<![\\p{L}\\p{N}#@/_.-])' + n.split(' ').map(esc).join('\\s+') + '(?![\\p{L}\\p{N}]|\\.[\\p{L}\\p{N}])', 'giu');
      out = out.replace(re, (m) => (m === n ? m : n));
    }
    return out;
  };
  const year = Number(new Date().toLocaleString('sv-SE', { timeZone: 'Europe/Vilnius' }).slice(0, 4));
  const srcYears = new Set((String(p.voiceover || '') + ' ' + String(p.title || '') + ' ' + String(p.slidesText || '')).match(/\b20\d{2}\b/g) || []);
  const fixYear = (t) => String(t).replace(/\b20\d{2}\b/g, (y) => (srcYears.has(y) ? y : String(year)));
  return { names: list, fixNames, fixYear };
})();
for (const k of Object.keys(cap)) { const c = cap[k]; if (c && typeof c === 'object') for (const f of ['text', 'title', 'description']) if (typeof c[f] === 'string') c[f] = capFix.fixNames(c[f]); }
if (cap.youtube && typeof cap.youtube === 'object') {
  if (Array.isArray(cap.youtube.tags)) cap.youtube.tags = cap.youtube.tags.map(t => capFix.fixYear(t));
  if (typeof cap.youtube.title === 'string') cap.youtube.title = capFix.fixYear(cap.youtube.title);
}
