/**
 * Just enough of the Wallet Standard to sign one transaction: Phantom, Solflare,
 * Backpack and other Solana wallets register themselves through these window events.
 * No keys ever reach TrueExit; the wallet signs and sends.
 */

interface WalletAccount {
  address: string;
  chains: readonly string[];
}
interface Wallet {
  name: string;
  icon: string;
  chains: readonly string[];
  accounts: readonly WalletAccount[];
  features: Record<string, unknown>;
}
interface ConnectFeature {
  connect(): Promise<{ accounts: readonly WalletAccount[] }>;
}
interface SignAndSendFeature {
  signAndSendTransaction(
    ...inputs: { account: WalletAccount; chain: string; transaction: Uint8Array }[]
  ): Promise<{ signature: Uint8Array }[]>;
}

const CHAIN = "solana:mainnet";
const registered: Wallet[] = [];
let listening = false;

function listen(): void {
  if (listening) return;
  listening = true;
  const api = {
    register: (...ws: Wallet[]) => {
      registered.push(...ws.filter((w) => !registered.includes(w)));
      return () => {};
    },
  };
  // Wallets that load later announce themselves; wallets already loaded answer app-ready.
  window.addEventListener("wallet-standard:register-wallet", (e) => (e as CustomEvent).detail(api));
  window.dispatchEvent(new CustomEvent("wallet-standard:app-ready", { detail: api }));
}
listen();

/** Installed wallets that can sign and send on Solana mainnet. */
export function solanaWallets(): Wallet[] {
  return registered.filter(
    (w) =>
      w.chains.includes(CHAIN) && "standard:connect" in w.features && "solana:signAndSendTransaction" in w.features,
  );
}

export interface Connected {
  wallet: Wallet;
  account: WalletAccount;
}

export async function connect(wallet: Wallet): Promise<Connected> {
  const { accounts } = await (wallet.features["standard:connect"] as ConnectFeature).connect();
  const account = accounts.find((a) => a.chains.includes(CHAIN)) ?? accounts[0];
  if (!account) throw new Error(`${wallet.name} shared no account.`);
  return { wallet, account };
}

/** Sign and send a base64 wire transaction; returns the base58 signature. */
export async function signAndSend(c: Connected, base64: string): Promise<string> {
  const transaction = Uint8Array.from(atob(base64), (ch) => ch.charCodeAt(0));
  const feature = c.wallet.features["solana:signAndSendTransaction"] as SignAndSendFeature;
  const [out] = await feature.signAndSendTransaction({ account: c.account, chain: CHAIN, transaction });
  if (!out) throw new Error("The wallet returned no signature.");
  return base58(out.signature);
}

const ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";

export function base58(bytes: Uint8Array): string {
  let n = 0n;
  for (const b of bytes) n = n * 256n + BigInt(b);
  let out = "";
  while (n > 0n) {
    out = ALPHABET[Number(n % 58n)] + out;
    n /= 58n;
  }
  for (const b of bytes) {
    if (b !== 0) break;
    out = "1" + out;
  }
  return out;
}
