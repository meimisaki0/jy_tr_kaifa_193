import { pgTable, serial, varchar, timestamp, jsonb, index } from "drizzle-orm/pg-core"
import { sql } from "drizzle-orm"



export const healthCheck = pgTable("health_check", {
	id: serial().notNull(),
	updatedAt: timestamp("updated_at", { withTimezone: true, mode: 'string' }).defaultNow(),
});

// 仓位管理器云端快照表 — 共享数据模式，所有设备读写同一条记录
export const portfolioSnapshots = pgTable(
  "portfolio_snapshots",
  {
    id: serial().primaryKey(),
    data_key: varchar("data_key", { length: 64 }).notNull().unique().default("shared"),
    data: jsonb("data").notNull(),
    created_at: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
    updated_at: timestamp("updated_at", { withTimezone: true }).defaultNow().notNull(),
  },
  (table) => [
    index("portfolio_snapshots_data_key_idx").on(table.data_key),
    index("portfolio_snapshots_updated_at_idx").on(table.updated_at),
  ]
);
