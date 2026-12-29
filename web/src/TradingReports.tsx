import { money, percent, points } from "./api";
import { DisclosureCard, Notice } from "./components";

type Stress = {
  buy_budget: string;
  sales: string;
  largest: string | null;
  floor: string;
  reserved: string;
  cushion: string;
  buy_gap_cost: string;
  scenarios: {
    kind: "reference" | "gap" | "buy_gap" | "partial" | "failed" | "no_sales";
    cash: string;
    status: "covered" | "below" | "debit";
  }[];
};

type Fill = {
  symbol: string;
  side: "buy" | "sell";
  planned: string;
  reference: string | null;
  raw_reference?: string;
  split_factor?: string | null;
  qty?: string;
  price?: string | null;
  cost?: string | null;
  state: string;
  outcome: "filled" | "partial" | "open" | "unknown" | "unsent" | "missed";
};

type Report = {
  pending: boolean;
  basis_pending?: boolean;
  unknown: boolean;
  filled: number;
  partial: number;
  missed: number;
  rows: Fill[];
  net?: string;
  buy?: string;
  sell?: string;
  allocation?: {
    cash: string;
    weight: string;
    holdings: { symbol: string; qty: string; weight: string; target: string }[];
  };
};

export type ReviewReports = {
  cash_stress?: Stress | null;
  execution_report?: Report | null;
};

function StressPreview({ stress: s, open }: { stress: Stress; open: boolean }) {
  const scenarios = {
    reference: "All orders at reference prices",
    gap: "Sell prices fall 5%",
    buy_gap: "Buy prices rise 5%",
    partial: "Half of each sale fills",
    failed: `Largest sale fails (${s.largest})`,
    no_sales: Number(s.buy_budget)
      ? "Buys fill before any sales"
      : "No sales fill",
  };
  const status = {
    covered: "Reserve met",
    below: "Below reserve",
    debit: "Cash debit",
  };
  const cushion = Number(s.cushion);
  const headroom =
    cushion === 0
      ? "At the reserve"
      : `${money(Math.abs(cushion))} ${cushion < 0 ? "below" : "above"} the reserve`;
  return (
    <DisclosureCard
      title="Cash stress test"
      open={open}
      summary={`${money(s.scenarios[0].cash)} at reference prices · ${headroom}`}
    >
      <div className="card-body trading-report">
        <p>
          Frozen plan · {money(s.buy_budget)} in buys · {money(s.sales)} in
          expected sales · {money(s.floor)} reserve
          {Number(s.reserved) > 0 &&
            ` (includes ${money(s.reserved)} held for recent funding)`}
          .
        </p>
        <table className="stress-table" aria-label="Projected cash by scenario">
          <thead>
            <tr>
              <th>Scenario</th>
              <th>Projected cash</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody>
            {s.scenarios.map((row) => (
              <tr key={row.kind}>
                <td>{scenarios[row.kind]}</td>
                <td>{money(row.cash)}</td>
                <td>
                  <span className={`stress-status ${row.status}`}>
                    {status[row.status]}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {Number(s.buy_budget) > 0 && (
          <p>
            Buys use fixed dollar amounts. At 5% higher prices, you receive
            4.76% fewer shares, worth {money(s.buy_gap_cost)} less at the plan
            prices.
          </p>
        )}
        <p>
          Each scenario changes one assumption. Estimates exclude fees and
          deferred buys.{" "}
          {s.largest &&
            Number(s.buy_budget) > 0 &&
            "A debit can persist if sales fail. "}
          This simulation sends no orders.
        </p>
      </div>
    </DisclosureCard>
  );
}

function costLabel(value?: string) {
  if (value == null) return "—";
  const amount = Number(value);
  return amount === 0
    ? money(0)
    : `${money(Math.abs(amount))} ${amount > 0 ? "worse" : "better"}`;
}

function ExecutionReport({
  report: r,
  cashTarget,
  deferred,
  recovery,
}: {
  report: Report;
  cashTarget: string;
  deferred: number;
  recovery: boolean;
}) {
  const a = r.basis_pending ? undefined : r.allocation;
  const counts = !r.rows.length
    ? "No orders in this plan"
    : `${r.filled} filled · ${r.partial} partial · ${r.missed} missed or unsent`;
  const largest = a?.holdings[0];
  const gap = largest ? Number(largest.weight) - Number(largest.target) : 0;
  return (
    <DisclosureCard
      title="Execution report"
      open
      summary={`${r.unknown ? "Verify fills" : r.pending ? "In progress" : "Recorded outcomes"} · ${counts}`}
    >
      <div className="card-body trading-report">
        {recovery && (
          <p>
            This report covers the remaining-trades review only. Earlier fills
            are in the original plan.
          </p>
        )}
        {r.basis_pending && !r.unknown ? (
          <Notice>
            Fills are recorded. Price differences and weights need verified
            split data. Refresh Performance after the execution session closes.
          </Notice>
        ) : r.unknown ? (
          <Notice error>
            Totals unavailable. Verify uncertain or replaced orders and their
            fills at Alpaca.
          </Notice>
        ) : (
          <>
            {r.pending && (
              <p>
                Provisional amounts include only fills reported so far. Refresh
                after execution.
              </p>
            )}
            <dl className="paper-facts">
              <div>
                <dt>Net vs. reference</dt>
                <dd>{costLabel(r.net)}</dd>
              </div>
              <div>
                <dt>Buys</dt>
                <dd>{costLabel(r.buy)}</dd>
              </div>
              <div>
                <dt>Sales</dt>
                <dd>{costLabel(r.sell)}</dd>
              </div>
              <div>
                <dt>Cash after fills</dt>
                <dd className={a && Number(a.cash) < 0 ? "debit" : ""}>
                  {a && money(a.cash)}
                </dd>
              </div>
            </dl>
            <p>
              Higher buy prices and lower sell prices count against you.
              Differences include overnight moves and exclude fees and unfilled
              amounts.
            </p>
          </>
        )}
        {deferred > 0 && (
          <p>
            {money(deferred)} in deferred buys excluded. See the saved plan in
            the trading tab for amounts by stock.
          </p>
        )}
        {r.rows.length > 0 && (
          <details open={r.unknown || r.partial > 0 || r.missed > 0}>
            <summary>Instructions and fills ({r.rows.length})</summary>
            <div
              className="table-scroll"
              tabIndex={0}
              role="region"
              aria-label="Instructions and fills"
            >
              <table>
                <thead>
                  <tr>
                    <th>Stock</th>
                    <th>Planned</th>
                    <th>Outcome</th>
                    <th>Filled shares</th>
                    <th>Reference</th>
                    <th>Avg. fill</th>
                    <th>Difference</th>
                  </tr>
                </thead>
                <tbody>
                  {r.rows.map((row) => (
                    <tr key={row.symbol}>
                      <td data-label="Stock">{row.symbol}</td>
                      <td data-label="Planned">
                        {row.side === "buy"
                          ? `Buy ${money(row.planned)}`
                          : `Sell ${row.planned} shares`}
                      </td>
                      <td data-label="Outcome">
                        {row.outcome === "partial" &&
                          row.state !== "partially_filled" &&
                          "Partial · "}
                        {row.state.replaceAll("_", " ")}
                      </td>
                      <td data-label="Filled shares">{row.qty ?? "—"}</td>
                      <td data-label="Reference">
                        {row.reference ? money(row.reference) : "—"}
                        {row.split_factor &&
                          Number(row.split_factor) !== 1 &&
                          row.raw_reference && (
                            <small>
                              {" "}
                              · {money(row.raw_reference)} before split
                            </small>
                          )}
                      </td>
                      <td data-label="Avg. fill">
                        {row.price ? money(row.price) : "—"}
                      </td>
                      <td data-label="Difference">
                        {row.price && row.cost != null
                          ? costLabel(row.cost)
                          : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        )}
        {a && (
          <>
            <p>
              Cash weight {percent(Number(a.weight))} vs.{" "}
              {percent(Number(cashTarget))} target.
              {largest &&
                Math.abs(gap) >= 0.00005 &&
                ` Largest stock gap · ${largest.symbol} ${points(gap)}.`}
            </p>
            <details>
              <summary>Holdings vs. targets</summary>
              <div
                className="table-scroll"
                tabIndex={0}
                role="region"
                aria-label="Holdings vs. targets"
              >
                <table>
                  <thead>
                    <tr>
                      <th>Holding</th>
                      <th>Shares</th>
                      <th>Target</th>
                      <th>After fills</th>
                      <th>Gap</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr>
                      <td data-label="Holding">Cash</td>
                      <td data-label="Shares">—</td>
                      <td data-label="Target">{percent(Number(cashTarget))}</td>
                      <td data-label="After fills">
                        {percent(Number(a.weight))}
                      </td>
                      <td data-label="Gap">
                        {points(Number(a.weight) - Number(cashTarget))}
                      </td>
                    </tr>
                    {a.holdings.map((h) => (
                      <tr key={h.symbol}>
                        <td data-label="Holding">{h.symbol}</td>
                        <td data-label="Shares">{h.qty}</td>
                        <td data-label="Target">{percent(Number(h.target))}</td>
                        <td data-label="After fills">
                          {percent(Number(h.weight))}
                        </td>
                        <td data-label="Gap">
                          {points(Number(h.weight) - Number(h.target))}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
            <p>
              Reconstructed from the starting account and recorded fills.
              Weights use plan reference prices and starting values for other
              holdings. Check Portfolio for current balances, fees and
              adjustments.
            </p>
          </>
        )}
      </div>
    </DisclosureCard>
  );
}

export function performancePath(env: "live" | "paper", plan?: string) {
  const params = new URLSearchParams({ account: env });
  if (plan) {
    params.set("view", "execution");
    params.set("plan", plan);
  }
  return "/performance?" + params;
}

export function PlanExecution({
  plan,
}: {
  plan: ReviewReports & {
    state: string;
    cash_weight: string;
    recovery_of?: string;
    deferred_buys?: { amount: string }[];
  };
}) {
  return (
    <>
      {plan.execution_report === null ? (
        <Notice error>
          Execution report unavailable. Check incomplete order or fill records
          directly at Alpaca.
        </Notice>
      ) : (
        plan.execution_report && (
          <ExecutionReport
            report={plan.execution_report}
            cashTarget={plan.cash_weight}
            recovery={!!plan.recovery_of}
            deferred={
              plan.deferred_buys?.reduce(
                (total, r) => total + Number(r.amount),
                0,
              ) ?? 0
            }
          />
        )
      )}
    </>
  );
}

export function PlanPreview({
  plan,
}: {
  plan: ReviewReports & { state: string };
}) {
  return (
    <>
      {plan.cash_stress === null ? (
        <Notice>Cash stress test unavailable for this saved plan.</Notice>
      ) : (
        plan.cash_stress && (
          <StressPreview
            stress={plan.cash_stress}
            open={plan.state === "prepared"}
          />
        )
      )}
    </>
  );
}
