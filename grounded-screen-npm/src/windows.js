export const WINDOW = 20000;
export const OVERLAP = 2000;
export const MAX_SPANS = 8;
export const MAX_CHUNKS = 10;

/**
 * Windows of at most `size` characters. Each later window starts `overlap`
 * characters before the previous one ended. A newline inside the last
 * `overlap` characters of a window that is not the tail ends that window,
 * and the newline is included. The next start always moves forward.
 * @param {string} text
 * @param {number} [size]
 * @param {number} [overlap]
 * @returns {{ start: number, text: string }[]}
 */
export function splitText(text, size = WINDOW, overlap = OVERLAP) {
  if (size < 1) throw new Error("size must be positive");
  const ov = size === 1 ? 0 : Math.max(0, Math.min(Number(overlap), size - 1));
  const pieces = [];
  const n = text.length;
  let pos = 0;
  while (pos < n) {
    let end = Math.min(n, pos + size);
    if (end < n && ov > 0) {
      const regionStart = Math.max(pos, end - ov);
      const cut = text.lastIndexOf("\n", end - 1);
      if (cut >= regionStart && cut > pos) end = cut + 1;
    }
    pieces.push({ start: pos, text: text.slice(pos, end) });
    if (end >= n) break;
    let next = end - ov;
    if (next <= pos) next = end;
    pos = next;
  }
  return pieces;
}

function isLocated(span) {
  return Number.isInteger(span.start) && Number.isInteger(span.end);
}

/**
 * Drop duplicate ranges and contained spans, sort by start, keep 8.
 * A duplicate is the same start and end. grounded stays true if either copy
 * is grounded. A span whose start and end lie inside a different span is
 * dropped. Partial overlaps stay. Spans missing an offset are appended after
 * the located spans and share the cap.
 * @param {{ text: string, start: number | null, end: number | null, grounded?: boolean }[]} spans
 */
export function mergeSpans(spans) {
  const unique = new Map();
  const missing = [];
  for (const span of spans) {
    if (!isLocated(span)) {
      missing.push(span);
      continue;
    }
    const key = `${span.start}:${span.end}`;
    const prev = unique.get(key);
    if (!prev) {
      unique.set(key, {
        text: span.text,
        start: span.start,
        end: span.end,
        grounded: Boolean(span.grounded),
      });
    } else if (span.grounded && !prev.grounded) {
      prev.grounded = true;
    }
  }
  const merged = [...unique.values()];
  const kept = [];
  for (const span of merged) {
    let contained = false;
    for (const other of merged) {
      if (other.start === span.start && other.end === span.end) continue;
      if (span.start >= other.start && span.end <= other.end) {
        contained = true;
        break;
      }
    }
    if (!contained) kept.push(span);
  }
  kept.sort((a, b) => a.start - b.start || a.end - b.end || (a.text < b.text ? -1 : a.text > b.text ? 1 : 0));
  const out = kept.slice(0, MAX_SPANS);
  const room = MAX_SPANS - out.length;
  if (room > 0) {
    for (const span of missing.slice(0, room)) {
      out.push({
        text: span.text,
        start: span.start ?? null,
        end: span.end ?? null,
        grounded: Boolean(span.grounded),
      });
    }
  }
  return out;
}

/**
 * Shift each window's spans by the window start, then merge.
 * @param {{ start: number, spans: { text: string, start: number | null, end: number | null, grounded?: boolean }[] }[]} windows
 */
export function mergeWindowResults(windows) {
  const shifted = [];
  for (const item of windows) {
    const origin = item.start;
    for (const span of item.spans || []) {
      shifted.push({
        text: span.text,
        start: isLocated(span) ? span.start + origin : null,
        end: isLocated(span) ? span.end + origin : null,
        grounded: Boolean(span.grounded),
      });
    }
  }
  return mergeSpans(shifted);
}
