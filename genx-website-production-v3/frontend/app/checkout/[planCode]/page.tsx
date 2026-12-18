"use client";

import { useEffect, useState } from "react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { AlertTriangle, ArrowLeft, CheckCircle2 } from "lucide-react";
import CheckoutForm from "@/components/CheckoutForm";
import { CheckoutOrder } from "@/lib/useCheckout";
import { usePlans } from "@/lib/usePlans";
import { isAuthenticated } from "@/lib/auth";

function money(amount: number, currency: string) {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency,
    maximumFractionDigits: 2,
  }).format(amount);
}

export default function CheckoutPage() {
  const router = useRouter();
  const params = useParams();
  const search = useSearchParams();
  const planCode = String(params?.planCode ?? "");
  const requestedCycle = search.get("cycle");
  const cycle = requestedCycle === "yearly" ? "yearly" : "monthly";
  const { plans, isLoading } = usePlans({ publicOnly: true });
  const plan = plans.find((item) => item.code === planCode);
  const [authed, setAuthed] = useState<boolean | null>(null);
  const [order, setOrder] = useState<CheckoutOrder | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => setAuthed(isAuthenticated()), 100);
    return () => clearTimeout(timer);
  }, []);

  useEffect(() => {
    if (authed === false) {
      const next = `/checkout/${planCode}?cycle=${cycle}`;
      router.replace(`/login?next=${encodeURIComponent(next)}`);
    }
  }, [authed, planCode, cycle, router]);

  if (isLoading || authed === null) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#0B0F17] text-slate-500">
        Loading…
      </div>
    );
  }

  if (!plan) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center gap-4 bg-[#0B0F17]">
        <AlertTriangle className="h-8 w-8 text-amber-400" />
        <div className="text-slate-300">Plan &quot;{planCode}&quot; not found</div>
        <Link href="/#pricing" className="rounded-lg border border-slate-700 px-4 py-2 text-sm text-slate-300 hover:border-slate-600">
          Back to pricing
        </Link>
      </div>
    );
  }

  if (plan.code === "firm_xl") {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center gap-4 bg-[#0B0F17] px-6 text-center">
        <div className="text-slate-300">{plan.name} is quoted on request.</div>
        <a
          href="https://wa.me/243832082287"
          target="_blank"
          rel="noopener noreferrer"
          className="rounded-lg bg-violet-500 px-4 py-2 text-sm font-semibold text-slate-900 hover:bg-violet-400"
        >
          Contact Sales
        </a>
        <Link href="/#pricing" className="text-sm text-slate-400 hover:text-slate-200">Back to pricing</Link>
      </div>
    );
  }

  const price = cycle === "yearly" ? plan.price_yearly : plan.price_monthly;

  return (
    <div className="min-h-screen bg-[#0B0F17] px-4 py-10 sm:px-6">
      <div className="mx-auto w-full max-w-2xl">
        <Link href="/#pricing" className="mb-5 inline-flex items-center gap-2 text-sm text-slate-400 hover:text-slate-200">
          <ArrowLeft className="h-4 w-4" /> Back to plans
        </Link>
        <section className="rounded-2xl border border-slate-800 bg-[#111723] p-6 sm:p-8">
          {order ? (
            <div className="text-center">
              <CheckCircle2 className="mx-auto h-10 w-10 text-emerald-400" />
              <h1 className="mt-4 text-2xl font-semibold text-slate-100">Order request received</h1>
              <p className="mt-2 text-sm leading-6 text-slate-400">
                Your request for {order.plan_name} has been saved. A GenX operator will contact your
                account email with payment instructions. Your plan will update after payment is manually confirmed.
              </p>
              <div className="mt-6 rounded-xl border border-slate-800 bg-[#0B0F17] p-4 text-left">
                <div className="flex justify-between gap-4 text-sm">
                  <span className="text-slate-400">Order reference</span>
                  <span className="font-mono text-slate-200">GX-{order.intent_id}</span>
                </div>
                <div className="mt-3 flex justify-between gap-4 text-sm">
                  <span className="text-slate-400">Plan</span>
                  <span className="text-slate-200">{order.plan_name} · {order.billing_cycle}</span>
                </div>
                <div className="mt-3 flex justify-between gap-4 text-sm">
                  <span className="text-slate-400">Amount due</span>
                  <span className="font-semibold text-emerald-300">{money(order.amount, order.currency)}</span>
                </div>
                <div className="mt-3 flex justify-between gap-4 text-sm">
                  <span className="text-slate-400">Status</span>
                  <span className="text-amber-300">Awaiting manual review</span>
                </div>
              </div>
              <Link href="/dashboard/billing" className="mt-6 inline-flex rounded-lg bg-emerald-500 px-5 py-2.5 text-sm font-semibold text-slate-900 hover:bg-emerald-400">
                Go to billing
              </Link>
            </div>
          ) : price <= 0 ? (
            <div className="text-center">
              <h1 className="text-2xl font-semibold text-slate-100">No checkout required</h1>
              <p className="mt-3 text-sm leading-6 text-slate-400">
                {plan.name} does not require payment. Manage your free plan from billing settings.
              </p>
              <Link href="/dashboard/billing/plans" className="mt-6 inline-flex rounded-lg bg-emerald-500 px-5 py-2.5 text-sm font-semibold text-slate-900 hover:bg-emerald-400">
                Manage plan
              </Link>
            </div>
          ) : (
            <>
              <div className="mb-6 border-b border-slate-800 pb-5">
                <p className="text-xs font-semibold uppercase tracking-[0.16em] text-emerald-300">Manual checkout</p>
                <h1 className="mt-2 text-2xl font-semibold text-slate-100">Complete your order</h1>
                <div className="mt-4 flex items-end justify-between gap-4">
                  <div>
                    <p className="font-medium text-slate-200">{plan.name} · {cycle}</p>
                    <p className="mt-1 text-xs text-slate-500">The plan is activated after payment is confirmed.</p>
                  </div>
                  <p className="text-xl font-semibold text-emerald-300">{money(price, plan.currency)}</p>
                </div>
              </div>
              <CheckoutForm
                planCode={plan.code}
                cycle={cycle}
                onSuccess={setOrder}
              />
            </>
          )}
        </section>
      </div>
    </div>
  );
}
