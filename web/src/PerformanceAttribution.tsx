import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, money, points, percent, shortDate } from "./api";
import { Notice } from "./components";
import { useEnvironment } from "./Paper";

type Holding = {
  symbol: string;
  sector: string;
  closed: boolean;
  gain: number;
  contribution: number;
  realized: number;
  unrealized: number;
};
type Result = {
  account_key: string;
  checked_at?: string;
  start: string;
  end: string;
  gain: number;
  stocks?: Holding[];
  income: Record<string, number | null>;
  cash_weight?: number;
  cash_effect?: number | null;
  issue?: string;
  linked_other?: number;
  execution?: {
    covered: number;
    total: number;
    to_open: number | null;
    from_open: number | null;
  };
};
type Amount = [string, number | null];

function Waterfall({ items, total }: { items: Amount[]; total: number }) {
  let balance = 0;
  const bars = items.map(([label, value]) => {
    const from = balance;
    balance += value ?? 0;
    return { label, value, from, to: balance };
  });
  bars.push(
    { label: "Unexplained", value: total - balance, from: balance, to: total },
    { label: "Investment gain", value: total, from: 0, to: total },
  );
  const min = Math.min(0, ...bars.map((b) => b.to)),
    max = Math.max(0, ...bars.map((b) => b.to));
  const scale = (v: number) => (100 * (v - min)) / (max - min || 1);
  return (
    <div className="waterfall" aria-label="Investment gain reconciliation">
      {bars.map(({ label, value, from, to }) => (
        <div key={label}>
          <span>{label}</span>
          <div aria-hidden="true">
            <i style={{ left: scale(0) + "%" }} />
            <b
              className={to < from ? "loss" : ""}
              style={{
                left: scale(Math.min(from, to)) + "%",
                width: Math.abs(scale(to) - scale(from)) + "%",
              }}
            />
          </div>
          <strong>
            {value == null ? "—" : money(Math.abs(value) < 0.005 ? 0 : value)}
          </strong>
        </div>
      ))}
    </div>
  );
}
function Contributors({
  stocks,
  other,
}: {
  stocks: Holding[];
  other?: number;
}) {
  const [sectors, group] = useState(false);
  const grouped = new Map<string, number>();
  for (const h of stocks)
    grouped.set(h.sector, (grouped.get(h.sector) ?? 0) + h.gain);
  const bars: Amount[] = sectors
    ? Array.from(grouped.entries()).sort((a, b) => b[1] - a[1])
    : stocks.map((s) => [s.symbol + (s.closed ? " · Sold" : ""), s.gain]);
  const max = Math.max(0.01, ...bars.map(([, x]) => Math.abs(x!)));
  return (
    <>
      <div className="monitor-line">
        <h3>Price gains and losses</h3>
        <div
          className="monitor-mode"
          role="group"
          aria-label="Group contributors"
        >
          <button aria-pressed={!sectors} onClick={() => group(false)}>
            Stocks
          </button>
          <button aria-pressed={sectors} onClick={() => group(true)}>
            Sectors
          </button>
        </div>
      </div>
      <div className="waterfall contributors">
        {bars.map(([name, x]) => (
          <div key={name}>
            <span>{name}</span>
            <div aria-hidden="true">
              <i style={{ left: "50%" }} />
              <b
                className={x! < 0 ? "loss" : ""}
                style={{
                  left: 50 + (Math.min(x!, 0) / max) * 50 + "%",
                  width: (Math.abs(x!) / max) * 50 + "%",
                }}
              />
            </div>
            <strong>{money(x!)}</strong>
          </div>
        ))}
      </div>
      <details>
        <summary>Realized and unrealized by stock</summary>
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Stock</th>
                <th>Sector</th>
                <th>Realized</th>
                <th>Unrealized</th>
                <th>Total</th>
                <th>Return contribution</th>
              </tr>
            </thead>
            <tbody>
              {stocks.map((s) => (
                <tr key={s.symbol}>
                  <td>{s.symbol}</td>
                  <td>{s.sector}</td>
                  <td>{money(s.realized)}</td>
                  <td>{money(s.unrealized)}</td>
                  <td>{money(s.gain)}</td>
                  <td>{points(s.contribution)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p>
          Daily price gains are divided by prior equity and linked using prior
          account growth. Income, fees and all other differences account for{" "}
          {points(other)} of the period return.
        </p>
      </details>
      <p>
        Average cost starts at the opening close of this period, including for
        shares held earlier. These are period gains, not tax lots. Sectors use
        the latest saved labels through the ending close. Dividends and charges
        appear separately above.
      </p>
    </>
  );
}

export function Attribution({
  start,
  end,
  revision,
  accountKey,
  checked,
  compact = false,
  executionOnly = false,
}: {
  start: string;
  end: string;
  revision: string;
  accountKey: string;
  checked?: string;
  compact?: boolean;
  executionOnly?: boolean;
}) {
  const { env } = useEnvironment();
  const q = useQuery({
    queryKey: ["attribution", env, accountKey, revision, start, end],
    enabled: false,
    retry: false,
    queryFn: () =>
      api<Result>(
        "/" + env + "/performance/attribution?start=" + start + "&end=" + end,
        {},
      ),
  });
  const data = q.isError ? undefined : q.data;
  const stocks = data?.stocks;
  const split = data?.execution;
  if (executionOnly)
    return (
      <div>
        <div className="monitor-line">
          <h3>Reference to open and open to fill</h3>
          <button
            className="button small secondary"
            disabled={q.isFetching}
            onClick={() => void q.refetch()}
          >
            {q.isFetching
              ? "Loading prices…"
              : data
                ? "Refresh breakdown"
                : "Load opening prices"}
          </button>
        </div>
        {q.error ? (
          <Notice error>{q.error.message}</Notice>
        ) : !data ? (
          <p>
            Match broker fills to saved instructions and daily opening prices.
            This may download prices.
          </p>
        ) : data.account_key !== accountKey || data.checked_at !== checked ? (
          <Notice>Account history changed. Refresh the breakdown.</Notice>
        ) : !split ? (
          <Notice>{data.issue}</Notice>
        ) : (
          <>
            <div className="monitor-line">
              <span>
                Reference to open{" "}
                <strong>
                  {split.to_open == null ? "—" : money(split.to_open)}
                </strong>
              </span>
              <span>
                Open to fill{" "}
                <strong>
                  {split.from_open == null ? "—" : money(split.from_open)}
                </strong>
              </span>
            </div>
            <p>
              Matched {split.covered} of {split.total} individual fills.
              Positive costs are adverse. Open to fill includes any delay after
              the opening print. Coverage can differ from the weekly plan
              totals.
            </p>
          </>
        )}
      </div>
    );
  const items: Amount[] = [
    ["Realized", stocks?.reduce((a, s) => a + s.realized, 0) ?? null],
    ["Unrealized", stocks?.reduce((a, s) => a + s.unrealized, 0) ?? null],
    ["Dividends, net", data?.income.dividends ?? null],
    ["Posted fees", data?.income.fees ?? null],
    ["Interest", data?.income.interest ?? null],
    ["Other cash", data?.income.other ?? null],
  ];
  return (
    <section className={compact ? "attribution-inline" : "card monitor-panel"}>
      <div className="monitor-line">
        <h2>{compact ? "Monthly contributors" : "Performance attribution"}</h2>
        <button
          className="button small secondary"
          disabled={q.isFetching}
          onClick={() => void q.refetch()}
        >
          {q.isFetching
            ? "Loading prices…"
            : data
              ? "Refresh attribution"
              : "Calculate attribution"}
        </button>
      </div>
      {q.error && <Notice error>{q.error.message}</Notice>}
      {!data ? (
        <p>
          Use saved fills, posted cash movements and daily market prices to
          explain account gains from {shortDate(start)} to {shortDate(end)}.
          This may download prices.
        </p>
      ) : data.account_key !== accountKey || data.checked_at !== checked ? (
        <Notice>History changed. Refresh attribution for this account.</Notice>
      ) : (
        <>
          {data.issue && (
            <Notice>
              {data.issue} Unavailable components stay in the unexplained
              amount.
            </Notice>
          )}
          <Waterfall items={items} total={data.gain} />
          <p>
            Unexplained includes missing components and differences in valuation
            or timing. Fills already include execution prices. Reference
            differences and estimated cash effects are not deducted again.{" "}
            {env === "paper" ? "Paper excludes dividend credits." : ""}
          </p>
          {stocks && (
            <>
              <div className="monitor-line">
                <span>
                  Estimated average cash weight{" "}
                  <strong>{percent(data.cash_weight)}</strong>
                </span>
                <span>
                  Cash effect vs. SPY{" "}
                  <strong>{points(data.cash_effect)}</strong>
                </span>
              </div>
              <p>
                Cash is estimated from equity less marked holdings. The effect
                sums the negative of each prior close’s cash weight times SPY’s
                daily return, before interest and compounding.
              </p>
              {stocks.length ? (
                <Contributors stocks={stocks} other={data.linked_other} />
              ) : (
                <p>No stock exposure identified.</p>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}
