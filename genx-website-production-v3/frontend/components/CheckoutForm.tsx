"use client";

import { useMemo, useRef, useState } from "react";
import { AlertTriangle, ChevronDown, CreditCard, Lock, Smartphone } from "lucide-react";
import {
  CheckoutOrder,
  CheckoutPayload,
  PaymentMethod,
  submitCheckout,
  validateCheckout,
} from "@/lib/useCheckout";
import {
  COUNTRIES,
  MOBILE_MONEY_COUNTRIES,
  MOBILE_MONEY_PROVIDERS,
  findCountry,
} from "@/lib/countries";

interface Props {
  planCode: string;
  cycle: "monthly" | "yearly";
  onSuccess: (order: CheckoutOrder) => void;
}

const MOBILE_PROVIDER_LABELS: Record<string, string> = {
  MPESA: "M-Pesa",
  AIRTEL: "Airtel Money",
  ORANGE: "Orange Money",
  MTN: "MTN MoMo",
  AFRIMONEY: "Afrimoney",
};

const MAX_E164_DIGITS = 15;

function groupDigits(value: string, size: number) {
  return value.match(new RegExp(`.{1,${size}}`, "g"))?.join(" ") ?? "";
}

export default function CheckoutForm({ planCode, cycle, onSuccess }: Props) {
  const [method, setMethod] = useState<PaymentMethod>("card");
  const [countryCode, setCountryCode] = useState("CD");
  const [nationalNumber, setNationalNumber] = useState("");
  const [momoProvider, setMomoProvider] = useState("MPESA");
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [globalError, setGlobalError] = useState<string | null>(null);
  const idempotencyKey = useRef<string | null>(null);

  const country = useMemo(() => findCountry(countryCode), [countryCode]);
  const dialCode = country?.dialCode ?? "";
  const maxNational = MAX_E164_DIGITS - dialCode.length;
  const providers = MOBILE_MONEY_PROVIDERS[countryCode] ?? [];
  const activeProvider = providers.includes(momoProvider) ? momoProvider : providers[0] ?? "";

  const selectMethod = (next: PaymentMethod) => {
    if (next === "mobile_money" && !MOBILE_MONEY_PROVIDERS[countryCode]) {
      setCountryCode("CD");
      setNationalNumber("");
    }
    setMethod(next);
  };

  const handlePhoneChange = (value: string) => {
    let digits = value.replace(/\D/g, "");
    if (dialCode && digits.startsWith(dialCode) && digits.length > maxNational) {
      digits = digits.slice(dialCode.length);
    }
    if (digits.length > 1 && digits.startsWith("0")) digits = digits.slice(1);
    setNationalNumber(digits.slice(0, maxNational));
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setErrors({});
    setGlobalError(null);

    const payload: CheckoutPayload = {
      plan_code: planCode,
      billing_cycle: cycle,
      payment_method: method,
      country_code: countryCode,
      ...(method === "mobile_money" && {
        phone_number: nationalNumber ? `+${dialCode}${nationalNumber}` : "",
        mobile_money_provider: activeProvider,
      }),
      idempotency_key: idempotencyKey.current ?? crypto.randomUUID(),
    };
    idempotencyKey.current = payload.idempotency_key;

    const validationErrors = validateCheckout(payload);
    if (Object.keys(validationErrors).length) {
      setErrors(validationErrors);
      return;
    }

    setBusy(true);
    try {
      const result = await submitCheckout(payload);
      if (!result.ok || !result.order) {
        setGlobalError(result.error ?? "Could not save your checkout request.");
        return;
      }
      onSuccess(result.order);
    } finally {
      setBusy(false);
    }
  };

  const countryField = (
    <div>
      <label htmlFor="checkout-country" className="mb-1.5 block text-xs uppercase tracking-wide text-slate-500">
        {method === "card" ? "Billing country" : "Country"}
      </label>
      <div className="relative">
        {method === "mobile_money" && (
          <span className="pointer-events-none absolute left-3 top-1/2 flex -translate-y-1/2 items-center">
            <Flag code={countryCode} />
          </span>
        )}
        <select
          id="checkout-country"
          value={countryCode}
          onChange={(event) => {
            setCountryCode(event.target.value);
            setNationalNumber("");
          }}
          autoComplete="country"
          className={`${SELECT_CLASS} ${method === "mobile_money" ? "!pl-11" : ""} ${errors.country_code ? "!border-red-500/60" : ""}`}
        >
          {(method === "mobile_money" ? MOBILE_MONEY_COUNTRIES : COUNTRIES).map((item) => (
            <option key={item.code} value={item.code}>
              {item.name}{method === "mobile_money" ? ` (+${item.dialCode})` : ""}
            </option>
          ))}
        </select>
        <ChevronDown className="pointer-events-none absolute right-4 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
      </div>
      {errors.country_code && <FieldError>{errors.country_code}</FieldError>}
    </div>
  );

  return (
    <form onSubmit={handleSubmit} className="space-y-5" noValidate>
      <div className="grid grid-cols-2 gap-2" role="group" aria-label="Choose a payment method">
        <MethodButton active={method === "card"} onClick={() => selectMethod("card")}>
          <CreditCard className="h-4 w-4" /> Card
        </MethodButton>
        <MethodButton active={method === "mobile_money"} onClick={() => selectMethod("mobile_money")}>
          <Smartphone className="h-4 w-4" /> Mobile Money
        </MethodButton>
      </div>

      {countryField}

      {method === "mobile_money" && (
        <div className="space-y-4">
          <div>
            <label htmlFor="checkout-provider" className="mb-1.5 block text-xs uppercase tracking-wide text-slate-500">
              Mobile Money provider
            </label>
            <div className="relative">
              <select
                id="checkout-provider"
                value={activeProvider}
                onChange={(event) => setMomoProvider(event.target.value)}
                className={SELECT_CLASS}
              >
                {providers.map((provider) => (
                  <option key={provider} value={provider}>
                    {MOBILE_PROVIDER_LABELS[provider] ?? provider}
                  </option>
                ))}
              </select>
              <ChevronDown className="pointer-events-none absolute right-4 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
            </div>
            {errors.mobile_money_provider && <FieldError>{errors.mobile_money_provider}</FieldError>}
          </div>

          <div>
            <label htmlFor="checkout-phone" className="mb-1.5 block text-xs uppercase tracking-wide text-slate-500">
              Mobile Money number
            </label>
            <div className={`flex h-[42px] items-stretch overflow-hidden rounded-lg border bg-[#0B0F17] ${errors.phone_number ? "border-red-500/60" : "border-slate-700 focus-within:border-emerald-500"}`}>
              <span className="flex h-full shrink-0 items-center gap-1.5 border-r border-slate-700 px-3 text-sm text-slate-300">
                <Flag code={countryCode} /> +{dialCode}
              </span>
              <input
                id="checkout-phone"
                type="tel"
                inputMode="numeric"
                autoComplete="tel-national"
                value={groupDigits(nationalNumber, 3)}
                onChange={(event) => handlePhoneChange(event.target.value)}
                placeholder="812 345 678"
                className="w-full min-w-0 bg-transparent px-3 py-2.5 text-sm text-slate-100 placeholder:text-slate-600 focus:outline-none"
              />
            </div>
            {errors.phone_number && <FieldError>{errors.phone_number}</FieldError>}
          </div>
        </div>
      )}

      <div className="rounded-lg border border-sky-500/20 bg-sky-500/[0.06] p-3 text-sm leading-6 text-slate-300">
        <p className="font-medium text-sky-200">Manual payment processing</p>
        <p>
          This submits an order request only. No payment is taken here and no card details are collected.
          A GenX operator will contact your account email with payment instructions. Your plan changes
          after the payment is confirmed.
        </p>
      </div>

      {globalError && (
        <div role="alert" className="flex items-center gap-2 rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-300">
          <AlertTriangle className="h-4 w-4 shrink-0" /> {globalError}
        </div>
      )}

      <button
        type="submit"
        disabled={busy}
        className="flex w-full items-center justify-center gap-2 rounded-lg bg-emerald-500 px-4 py-3 text-sm font-semibold text-slate-900 transition hover:bg-emerald-400 disabled:opacity-60"
      >
        {busy ? "Saving order…" : <><Lock className="h-4 w-4" /> Submit order request</>}
      </button>
      <p className="text-center text-xs text-slate-500">
        Your request is securely recorded for manual follow-up. No card number or security code is stored.
      </p>
    </form>
  );
}

const SELECT_CLASS =
  "h-[42px] w-full cursor-pointer appearance-none rounded-lg border border-slate-700 bg-[#0B0F17] pl-3 pr-10 text-sm text-slate-100 focus:border-emerald-500 focus:outline-none";

function MethodButton({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={`flex items-center justify-center gap-2 rounded-lg border px-3 py-3 text-sm font-medium transition ${
        active
          ? "border-emerald-500 bg-emerald-500/10 text-emerald-300"
          : "border-slate-700 bg-[#0B0F17] text-slate-400 hover:border-slate-600"
      }`}
    >
      {children}
    </button>
  );
}

function FieldError({ children }: { children: React.ReactNode }) {
  return <div className="mt-1 text-xs text-red-400">{children}</div>;
}

function Flag({ code }: { code: string }) {
  const [failed, setFailed] = useState<string | null>(null);
  if (failed === code) {
    return <span className="text-[10px] font-semibold leading-none text-slate-400">{code}</span>;
  }
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={`https://flagcdn.com/w40/${code.toLowerCase()}.png`}
      srcSet={`https://flagcdn.com/w80/${code.toLowerCase()}.png 2x`}
      width={20}
      height={15}
      alt=""
      aria-hidden="true"
      onError={() => setFailed(code)}
      className="block h-[15px] w-5 rounded-[2px] object-cover"
    />
  );
}
