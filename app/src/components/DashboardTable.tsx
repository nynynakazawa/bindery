import { Table, TableBody, TableCell, TableHead, TableRow, TableSortLabel } from "@mui/material";
import type { ReactNode } from "react";

export interface Column<Key extends string> {
  key: Key;
  label: string;
  width: number;
  numeric?: boolean;
}

export function DashboardTable<Row, Key extends string>({ label, columns, rows, rowKey, selected, open, render, sort, onSort }: {
  label: string;
  columns: Column<Key>[];
  rows: Row[];
  rowKey: (row: Row) => string;
  selected?: string;
  open: (row: Row) => void;
  render: (row: Row, column: Key) => ReactNode;
  sort: { key: Key; direction: "asc" | "desc" };
  onSort: (key: Key) => void;
}) {
  const minWidth = columns.reduce((sum, { width }) => sum + width, 0);
  return <div className="table-scroll" tabIndex={0} aria-label={label}>
    <Table size="small" aria-label={label} sx={{ minWidth, tableLayout: "fixed" }}>
      <colgroup>{columns.map(({ key, width }, index) => <col key={key} style={index ? { width } : undefined} />)}</colgroup>
      <TableHead><TableRow>{columns.map(({ key, label, numeric }) => <TableCell key={key} align={numeric ? "right" : "left"}
        sortDirection={sort.key === key ? sort.direction : false}>
        <TableSortLabel active={sort.key === key} direction={sort.key === key ? sort.direction : "asc"} onClick={() => onSort(key)}>
          {label}
        </TableSortLabel>
      </TableCell>)}</TableRow></TableHead>
      <TableBody>{rows.map((row) => <TableRow key={rowKey(row)} hover selected={selected === rowKey(row)} onClick={() => open(row)}>
        {columns.map(({ key, numeric }, index) => <TableCell key={key} align={numeric ? "right" : "left"}>
          {index === 0 ? <button type="button" className="table-note" onClick={(event) => { event.stopPropagation(); open(row); }}>{render(row, key)}</button> : render(row, key)}
        </TableCell>)}
      </TableRow>)}</TableBody>
    </Table>
  </div>;
}
