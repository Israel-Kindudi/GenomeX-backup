import { api } from "./api";

export type PaymentMethod = "card" | "mobile_money";

export interface CheckoutPayload {
  plan_code: string;
  billing_cycle: "monthly" | "yearly";
  payment_method: PaymentMethod;
  country_code: string;
  phone_number?: string;
  mobile_money_provider?: string;
  idempotency_key: string;
}

export interface CheckoutOrder {
  intent_id: number;
  status: "pending_manual_review" | string;
  amount: number;
  currency: string;
  plan_name: string;
  billing_cycle: "monthly" | "yearly";
}

export interface CheckoutResult {
  ok: boolean;
  order?: CheckoutOrder;
  error?: string;
}

export async function submitCheckout(payload: CheckoutPayload): Promise<CheckoutResult> {
  try {
    const response = await api.post<CheckoutOrder>("/api/payments/checkout", payload);
    return { ok: true, order: response.data };
  } catch (error: unknown) {
    if (typeof error === "object" && error !== null && "response" in error) {
      const response = (error as { response?: { data?: { detail?: string } } }).response;
      if (response?.data?.detail) return { ok: false, error: response.data.detail };
    }
    return {
      ok: false,
      error: error instanceof Error ? error.message : "Checkout request failed",
    };
  }
}

export function validateCheckout(payload: CheckoutPayload): Record<string, string> {
  const errors: Record<string, string> = {};

  if (!/^[A-Z]{2}$/.test(payload.country_code)) {
    errors.country_code = "Choose your country";
  }

  if (payload.payment_method === "mobile_money") {
    if (!payload.phone_number) {
      errors.phone_number = "Mobile Money number required";
    } else if (!/^\+\d{8,15}$/.test(payload.phone_number)) {
      errors.phone_number = "Invalid phone number";
    }
    if (!payload.mobile_money_provider) {
      errors.mobile_money_provider = "Choose a provider";
    }
  }

  return errors;
}
