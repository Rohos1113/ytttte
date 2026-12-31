/* eslint-disable @next/next/no-img-element -- SVG-логотипы из /public, оптимизация не нужна */

/**
 * Иконка способа оплаты: монета плюс маленький бейдж сети.
 *
 * Логотипы — `cryptocurrency-icons` (CC0-1.0), положены в `/public/crypto`
 * статикой: никакого CDN, никакой зависимости от сети у клиента.
 *
 * **Зачем бейдж сети.** USDT в TRON и USDT в Ethereum — разные способы с разными
 * адресами и комиссиями, и одинаковый значок USDT делал их неразличимыми до
 * чтения подписи. Бейдж показывает сеть ровно там, где монета одна и та же; у
 * нативных монет (BTC, ETH, TRX) сеть и есть монета, и бейдж не нужен.
 *
 * Неизвестная монета получает буквенный кружок, а не пустоту — список обязан
 * оставаться читаемым, даже если шлюз вернул валюту, которой нет в спрайте.
 */

const FILES: Record<string, string> = {
  btc: "btc",
  ltc: "ltc",
  bch: "bch",
  eth: "eth",
  trx: "trx",
  bnb: "bnb",
  pol: "pol",
  matic: "pol",
  usdt: "usdt",
  usdc: "usdc",
  dai: "dai",
  xmr: "xmr",
};

/** Сеть → файл значка. Только там, где сеть отличается от монеты. */
const NETWORKS: Record<string, string> = {
  tron: "trx",
  ethereum: "eth",
  bsc: "bnb",
  polygon: "pol",
  bitcoin: "btc",
  litecoin: "ltc",
  "bitcoin-cash": "bch",
  monero: "xmr",
};

const COLORS: Record<string, string> = {
  btc: "#f7931a",
  eth: "#627eea",
  trx: "#eb0029",
  usdt: "#26a17b",
};

export function CoinIcon({
  asset,
  network,
  size = 22,
}: {
  asset?: string | null;
  network?: string | null;
  size?: number;
}) {
  const key = (asset ?? "").trim().toLowerCase();
  const net = (network ?? "").trim().toLowerCase();
  const file = FILES[key];

  if (!file) {
    const label = key.slice(0, 2).toUpperCase() || "?";
    return (
      <span
        aria-hidden
        className="flex shrink-0 items-center justify-center rounded-full text-[10px] font-bold text-white"
        style={{ width: size, height: size, background: COLORS[key] ?? "#3f3f46" }}
      >
        {label}
      </span>
    );
  }

  const netFile = NETWORKS[net];
  // Бейдж только когда сеть — отдельная сущность: у BTC/ETH/TRX значок уже и есть сеть.
  const needsBadge = Boolean(netFile) && netFile !== file;

  return (
    <span className="relative inline-flex shrink-0" style={{ width: size, height: size }} aria-hidden>
      <img
        src={`/crypto/${file}.svg`}
        width={size}
        height={size}
        alt=""
        className="shrink-0"
        style={{ width: size, height: size }}
      />
      {needsBadge ? (
        <span
          className="absolute -bottom-1 -right-1 flex items-center justify-center rounded-full bg-[#141417] p-[1px] ring-1 ring-black/40"
          style={{ width: Math.max(9, Math.round(size * 0.48)), height: Math.max(9, Math.round(size * 0.48)) }}
        >
          <img
            src={`/crypto/${netFile}.svg`}
            width={Math.max(8, Math.round(size * 0.42))}
            height={Math.max(8, Math.round(size * 0.42))}
            alt=""
            style={{ width: Math.max(8, Math.round(size * 0.42)), height: Math.max(8, Math.round(size * 0.42)) }}
          />
        </span>
      ) : null}
    </span>
  );
}
