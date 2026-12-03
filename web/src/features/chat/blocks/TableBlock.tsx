import { Table2 } from "lucide-react";
import { useMemo, useState } from "react";

import { useConfig } from "../../../config";
import { Badge, cx, formatCount, Pagination, ScrollRegion, sortBy, SortHeader, table, type SortState } from "../../../ui";
import type { ResultField, Scalar } from "../types";
import { cellText, toNumber } from "./format";
import type { BlockProps } from "./registry";

export interface TableData {
  readonly fields: readonly ResultField[];
  readonly rows: readonly (readonly Scalar[])[];
  readonly truncated: boolean;
  /** Start collapsed: a chart above already shows the data. */
  readonly collapsed: boolean;
}

type Row = readonly Scalar[];
const UNSORTED = "";

/** The rows, sortable by any column, a page at a time (UI_PAGE_SIZE). */
export function TableBlock({ data }: BlockProps<TableData>) {
  const config = useConfig();
  const { locale, currency, pageSize } = {
    locale: config.ui.defaultLocale,
    currency: config.ui.currency,
    pageSize: config.ui.pageSize,
  };
  const { fields, rows, truncated } = data;
  const [sort, setSort] = useState<SortState<string>>({ key: UNSORTED, direction: "asc" });
  const [page, setPage] = useState(0);
  const index = useMemo(() => new Map(fields.map((f, i) => [f.name, i])), [fields]);

  const sorted = useMemo(() => {
    if (sort.key === UNSORTED) return rows;
    return sortBy<Row, string>(rows, sort, (row, key) => {
      const i = index.get(key) as number;
      const value = row[i] ?? null;
      return fields[i]?.role === "metric" ? toNumber(value) : value;
    });
  }, [rows, sort, index, fields]);

  const pages = Math.max(1, Math.ceil(sorted.length / pageSize));
  const current = Math.min(page, pages - 1);
  const shown = sorted.slice(current * pageSize, (current + 1) * pageSize);
  const formats = { locale, currency };
  const count = `${formatCount(rows.length, locale)} ${rows.length === 1 ? "row" : "rows"}`;

  return (
    <details open={!data.collapsed} className="group rounded-md border border-border">
      <summary className="flex cursor-pointer select-none items-center gap-2 px-3 py-2 text-xs text-muted hover:text-fg">
        <Table2 aria-hidden className="size-3.5" />
        <span className="font-medium">Data</span>
        <span>{count}</span>
        {truncated && <Badge tone="warning">more rows than shown</Badge>}
      </summary>
      <ScrollRegion label="Result rows" className="border-t border-border">
        <table className={table.table} aria-label={`Result, ${count}`}>
          <thead className={table.head}>
            <tr>
              {fields.map((field) => (
                <SortHeader
                  key={field.name}
                  label={field.label}
                  column={field.name}
                  sort={sort}
                  onSort={(next) => {
                    setSort(next);
                    setPage(0);
                  }}
                  align={field.role === "metric" ? "right" : "left"}
                  title={field.name}
                />
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((row, r) => (
              <tr key={current * pageSize + r} className={table.row}>
                {fields.map((field, c) => {
                  const value = row[c] ?? null;
                  return (
                    <td key={field.name} className={cx(field.role === "metric" ? table.num : table.td, value === null && "text-subtle")}>
                      {cellText(value, field, formats)}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </ScrollRegion>
      {pages > 1 && (
        <div className="border-t border-border py-2">
          <Pagination page={current} pages={pages} onPage={setPage} summary={count} />
        </div>
      )}
    </details>
  );
}
