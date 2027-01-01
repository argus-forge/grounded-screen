import { mkdirSync, openSync, closeSync, readFileSync, writeFileSync, renameSync, unlinkSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { homedir } from "node:os";

export const DEFAULT_DAILY_CAP_USDC = "0.50";
export const CAP_ENV = "GROUNDED_SCREEN_DAILY_CAP_USDC";
export const STATE_ENV = "GROUNDED_SCREEN_STATE_FILE";
const USDC_SCALE = 1_000_000n;

/**
 * USDC decimal string to atomic units (6 decimals). Null when the string is not a finite amount.
 * @param {string} value
 * @returns {bigint | null}
 */
export function usdcToAtomic(value) {
  const raw = String(value ?? "").trim();
  if (!/^\d+(\.\d+)?$/.test(raw)) return null;
  const [whole, frac = ""] = raw.split(".");
  if (frac.length > 6) return null;
  const padded = (frac + "000000").slice(0, 6);
  return BigInt(whole) * USDC_SCALE + BigInt(padded);
}

/**
 * Daily cap in atomic units. An empty or invalid value uses 0.50 USDC.
 * @param {NodeJS.ProcessEnv} env
 * @returns {bigint}
 */
export function dailyCapAtomic(env) {
  const raw = String(env[CAP_ENV] ?? "").trim();
  const parsed = usdcToAtomic(raw || DEFAULT_DAILY_CAP_USDC);
  if (parsed === null) return usdcToAtomic(DEFAULT_DAILY_CAP_USDC);
  return parsed;
}

/**
 * Same default path as the Python client: GROUNDED_SCREEN_STATE_FILE, else
 * $XDG_STATE_HOME/grounded-screen/spend.json, else ~/.local/state/grounded-screen/spend.json.
 * @param {NodeJS.ProcessEnv} env
 * @returns {string}
 */
export function defaultStateFile(env) {
  const explicit = String(env[STATE_ENV] ?? "").trim();
  if (explicit) return explicit;
  const base = String(env.XDG_STATE_HOME ?? "").trim();
  const root = base || join(homedir(), ".local", "state");
  return join(root, "grounded-screen", "spend.json");
}

function todayUtc(clock) {
  return clock().toISOString().slice(0, 10);
}

function readLedger(path) {
  try {
    const data = JSON.parse(readFileSync(path, "utf8"));
    return data && typeof data === "object" && !Array.isArray(data) ? data : {};
  } catch {
    return {};
  }
}

function writeLedger(path, data) {
  mkdirSync(dirname(path), { recursive: true });
  const tmp = path + ".tmp";
  const ordered = {};
  for (const key of Object.keys(data).sort()) ordered[key] = data[key];
  writeFileSync(tmp, JSON.stringify(ordered), "utf8");
  renameSync(tmp, path);
}

function withLock(lockPath, fn) {
  const start = Date.now();
  let fd;
  for (;;) {
    try {
      fd = openSync(lockPath, "wx");
      break;
    } catch (err) {
      if (!err || err.code !== "EEXIST") throw err;
      try {
        const age = Date.now() - statSync(lockPath).mtimeMs;
        if (age > 10000) unlinkSync(lockPath);
      } catch {
        // The holder removed the lock between the stat and the retry.
      }
      if (Date.now() - start > 10000) {
        throw new Error("spend ledger lock timed out");
      }
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 25);
    }
  }
  try {
    return fn();
  } finally {
    closeSync(fd);
    try {
      unlinkSync(lockPath);
    } catch {
      // Another waiter may already have replaced the lock.
    }
  }
}

export class SpendLedger {
  /**
   * @param {string} path
   * @param {() => Date} [clock]
   */
  constructor(path, clock = () => new Date()) {
    this.path = path;
    this.clock = clock;
  }

  /**
   * Record amount for today when the total stays within cap.
   * @param {bigint} amount
   * @param {bigint} cap
   * @returns {boolean}
   */
  reserve(amount, cap) {
    return withLock(this.path + ".lock", () => {
      const data = readLedger(this.path);
      const day = todayUtc(this.clock);
      const spent = BigInt(data[day] ?? 0);
      if (spent + amount > cap) return false;
      const keep = Object.keys(data).filter((key) => key !== day).sort().slice(-6);
      const next = {};
      for (const key of keep) next[key] = data[key];
      next[day] = Number(spent + amount);
      writeLedger(this.path, next);
      return true;
    });
  }

  /**
   * Undo a reservation the server did not take.
   * @param {bigint} amount
   */
  release(amount) {
    if (amount <= 0n) return;
    withLock(this.path + ".lock", () => {
      const data = readLedger(this.path);
      const day = todayUtc(this.clock);
      const spent = BigInt(data[day] ?? 0);
      const next = spent > amount ? spent - amount : 0n;
      data[day] = Number(next);
      writeLedger(this.path, data);
    });
  }
}
