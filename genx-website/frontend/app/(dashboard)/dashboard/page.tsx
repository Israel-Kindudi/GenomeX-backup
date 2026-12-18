"use client";

import LiveTerminal from "@/components/LiveTerminal";
import AccountOverview from "@/components/AccountOverview";

export default function DashboardPage() {
  return (
    <>
      <AccountOverview />
      <LiveTerminal />
    </>
  );
}