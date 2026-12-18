"use client";
import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, CreditCard, Users } from "lucide-react";
import { useUsers, AdminUser } from "@/lib/useUsers";
import { api } from "@/lib/api";
import UsersTable from "@/components/UsersTable";
import UserDrawer from "@/components/UserDrawer";

type ManualCheckoutRequest = {
  id: number;
  user_email: string;
  full_name: string;
  plan_name: string;
  plan_code: string;
  billing_cycle: "monthly" | "yearly";
  amount: number;
  currency: string;
  status: string;
  created_at: string | null;
  payment_method: "card" | "mobile_money";
  country_code: string | null;
  phone_number: string | null;
  mobile_money_provider: string | null;
};

function requestDate(value: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString();
}

export default function UsersPage() {
  const { users, isLoading, mutate } = useUsers();
  const [selected, setSelected] = useState<AdminUser | null>(null);
  const [requests, setRequests] = useState<ManualCheckoutRequest[]>([]);
  const [requestError, setRequestError] = useState("");
  const [busyRequest, setBusyRequest] = useState<number | null>(null);

  const refreshRequests = useCallback(async () => {
    try {
      const response = await api.get<ManualCheckoutRequest[]>("/api/payments/operator/requests");
      setRequests(response.data);
      setRequestError("");
    } catch (error) {
      const detail = typeof error === "object" && error !== null && "response" in error
        ? (error as { response?: { data?: { detail?: string } } }).response?.data?.detail
        : undefined;
      setRequestError(detail ?? "Could not load manual checkout requests.");
    }
  }, []);

  useEffect(() => {
    void refreshRequests();
  }, [refreshRequests]);

  async function updateRequest(request: ManualCheckoutRequest, action: "confirm" | "reject") {
    const prompt = action === "confirm"
      ? `Confirm you have received ${request.amount} ${request.currency} for ${request.user_email}?`
      : `Reject the checkout request from ${request.user_email}?`;
    if (!window.confirm(prompt)) return;
    setBusyRequest(request.id);
    setRequestError("");
    try {
      await api.post(`/api/payments/operator/requests/${request.id}/${action}`);
      await refreshRequests();
      if (action === "confirm") await mutate();
    } catch (error) {
      const detail = typeof error === "object" && error !== null && "response" in error
        ? (error as { response?: { data?: { detail?: string } } }).response?.data?.detail
        : undefined;
      setRequestError(detail ?? "Could not update the checkout request.");
    } finally {
      setBusyRequest(null);
    }
  }

  return (
    <div className="space-y-4 p-6">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <Users className="h-5 w-5 text-emerald-400" />
          <h1 className="text-xl font-semibold text-slate-100">Users</h1>
          <span className="rounded-full border border-slate-700 px-2 py-0.5 text-xs text-slate-400">
            {users.length}
          </span>
        </div>
      </div>

      <section className="space-y-4 rounded-xl border border-slate-800 bg-[#111723] p-5">
        <div className="flex items-center gap-3">
          <CreditCard className="h-5 w-5 text-emerald-400" />
          <div>
            <h2 className="font-semibold text-slate-100">Manual checkout requests</h2>
            <p className="text-xs text-slate-400">Confirm an order only after payment has been received outside GenX.</p>
          </div>
        </div>
        {requestError && <p role="alert" className="rounded-lg border border-rose-900 bg-rose-950/40 p-3 text-sm text-rose-200">{requestError}</p>}
        {requests.length === 0 ? (
          <p className="rounded-lg border border-slate-800 bg-[#0B0F17] p-4 text-sm text-slate-500">No checkout requests yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-slate-800">
            <table className="w-full min-w-[900px] text-left text-sm">
              <thead className="bg-[#0B0F17] text-xs uppercase tracking-wide text-slate-500">
                <tr>
                  <th className="px-3 py-3">Customer</th>
                  <th className="px-3 py-3">Plan</th>
                  <th className="px-3 py-3">Requested payment</th>
                  <th className="px-3 py-3">Amount</th>
                  <th className="px-3 py-3">Status / date</th>
                  <th className="px-3 py-3">Action</th>
                </tr>
              </thead>
              <tbody>
                {requests.map((request) => (
                  <tr key={request.id} className="border-t border-slate-800/70">
                    <td className="px-3 py-3">
                      <div className="text-slate-200">{request.full_name || request.user_email}</div>
                      <div className="text-xs text-slate-500">{request.user_email}</div>
                    </td>
                    <td className="px-3 py-3 text-slate-300">{request.plan_name} · {request.billing_cycle}</td>
                    <td className="px-3 py-3 text-slate-300">
                      {request.payment_method === "mobile_money"
                        ? `${request.mobile_money_provider ?? "Mobile Money"} · ${request.phone_number ?? "No number"}`
                        : `Card · contact customer (${request.country_code ?? "country not set"})`}
                    </td>
                    <td className="px-3 py-3 font-mono text-slate-200">
                      {new Intl.NumberFormat("en-US", { style: "currency", currency: request.currency }).format(request.amount)}
                    </td>
                    <td className="px-3 py-3">
                      <div className={request.status === "pending_manual_review" ? "text-amber-300" : "text-slate-300"}>{request.status.replaceAll("_", " ")}</div>
                      <div className="text-xs text-slate-500">{requestDate(request.created_at)}</div>
                    </td>
                    <td className="px-3 py-3">
                      {request.status === "pending_manual_review" ? (
                        <div className="flex gap-2">
                          <button
                            type="button"
                            disabled={busyRequest === request.id}
                            onClick={() => void updateRequest(request, "confirm")}
                            className="inline-flex items-center gap-1 rounded-md bg-emerald-500 px-2.5 py-1.5 text-xs font-medium text-slate-950 disabled:opacity-50"
                          >
                            <CheckCircle2 className="h-3.5 w-3.5" /> Confirm received
                          </button>
                          <button
                            type="button"
                            disabled={busyRequest === request.id}
                            onClick={() => void updateRequest(request, "reject")}
                            className="rounded-md border border-slate-700 px-2.5 py-1.5 text-xs text-slate-300 disabled:opacity-50"
                          >
                            Reject
                          </button>
                        </div>
                      ) : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <UsersTable
        users={users}
        loading={isLoading}
        onSelect={setSelected}
        selectedId={selected?.id ?? null}
      />

      <UserDrawer
        user={selected}
        onClose={() => setSelected(null)}
        onChanged={() => {
          mutate();
          setSelected(null);
        }}
      />
    </div>
  );
}