import Link from "next/link";

export default function DashboardFooter() {
  return (
    <footer className="border-t border-slate-800/80 px-6 py-5">
      <p className="mx-auto max-w-6xl text-xs leading-5 text-slate-500">
        Trading involves risk, including possible loss of capital. Past performance
        is not a reliable indicator of future results. Dashboard content is for
        informational purposes and is not an offer or individualized investment
        recommendation. For full details on data use, service terms, and risks,
        review our{" "}
        <Link
          href="https://vortech.markets/privacy-policy.html"
          target="_blank"
          rel="noopener noreferrer"
          className="text-slate-400 underline decoration-slate-700 underline-offset-2 transition-colors hover:text-slate-200"
        >
          Privacy Policy
        </Link>
        ,{" "}
        <Link
          href="https://vortech.markets/terms.html"
          target="_blank"
          rel="noopener noreferrer"
          className="text-slate-400 underline decoration-slate-700 underline-offset-2 transition-colors hover:text-slate-200"
        >
          Terms &amp; Conditions
        </Link>
        , and{" "}
        <Link
          href="https://vortech.markets/risk-disclosure.html"
          target="_blank"
          rel="noopener noreferrer"
          className="text-slate-400 underline decoration-slate-700 underline-offset-2 transition-colors hover:text-slate-200"
        >
          Risk Disclosures
        </Link>
        .
      </p>
      <p className="mx-auto mt-3 max-w-6xl text-right text-xs text-slate-500">
        © {new Date().getFullYear()} Vortech Markets. All Rights Reserved.
      </p>
    </footer>
  );
}
