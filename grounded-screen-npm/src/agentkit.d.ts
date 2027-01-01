import type { z } from "zod";
import type { SpendLedger } from "./ledger.js";

export declare const DEFAULT_SCREEN_URL: string;
export declare const SCREEN_URL_ENV: string;
export declare const PER_CALL_CAP_ENV: string;
export declare const BASE_NETWORK: string;
export declare const BASE_USDC: string;
export declare const SCREEN_CEILING_ATOMIC: bigint;
export declare const ACTION_DESCRIPTION: string;

export interface EvmWalletProviderLike {
  getAddress(): string;
  signTypedData(typedData: Record<string, unknown>): Promise<`0x${string}`>;
  getNetwork?(): { protocolFamily?: string; networkId?: string; chainId?: string };
  toSigner?(): unknown;
}

export interface ScreenSpan {
  text: string;
  start: number | null;
  end: number | null;
}

export interface ScreenTextResult {
  verdict: "clean" | "injection" | "partial_screen" | null;
  spans: ScreenSpan[];
  screened: boolean;
  paid_atomic: number;
  reason?: string;
  error?: string;
  transaction?: string;
}

export interface ScreenTextOptions {
  walletProvider: EvmWalletProviderLike;
  source?: string | null;
  maxChunks?: number;
  url?: string;
  env?: NodeJS.ProcessEnv;
  stateFile?: string;
  ledger?: SpendLedger;
  fetchImpl?: typeof fetch;
}

export interface GroundedScreenActionProviderOptions {
  url?: string;
  env?: NodeJS.ProcessEnv;
  stateFile?: string;
  ledger?: SpendLedger;
  maxChunks?: number;
  fetchImpl?: typeof fetch;
}

export declare const ScreenTextSchema: z.ZodObject<{
  text: z.ZodString;
  source: z.ZodOptional<z.ZodString>;
}>;

export declare function perCallCapAtomic(env?: NodeJS.ProcessEnv, ceiling?: bigint): bigint;
export declare function supportsBaseMainnet(network: unknown): boolean;
export declare function walletProviderToClientEvmSigner(walletProvider: EvmWalletProviderLike): {
  address: string;
  signTypedData(typedData: Record<string, unknown>): Promise<`0x${string}`>;
};
export declare function screenText(text: string, options: ScreenTextOptions): Promise<ScreenTextResult>;

export declare class GroundedScreenActionProvider {
  readonly name: string;
  readonly actionProviders: unknown[];
  constructor(options?: GroundedScreenActionProviderOptions);
  supportsNetwork(network: unknown): boolean;
  screen_text(walletProvider: EvmWalletProviderLike, args: { text: string; source?: string }): Promise<string>;
  getActions(walletProvider: EvmWalletProviderLike): Array<{
    name: string;
    description: string;
    schema: typeof ScreenTextSchema;
    invoke: (args: { text: string; source?: string }) => Promise<string>;
  }>;
}

export declare function groundedScreenActionProvider(
  options?: GroundedScreenActionProviderOptions,
): GroundedScreenActionProvider;
