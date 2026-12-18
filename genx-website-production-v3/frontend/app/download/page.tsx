import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = {
  title: "Download GenX Bridge",
  description:
    "Download GenX Desktop for Windows and learn how to connect its MT5 bridge.",
  alternates: { canonical: "/download" },
};

const installerSha256 =
  "FD3E5C0B02BEA64D9F07B593E5E9F536C5182E2AB4453F9E0D12F153154795EE";

const steps = [
  {
    number: "01",
    title: "Install GenX Desktop",
    description:
      "Download the Windows installer, run it, and follow the setup prompts. Open GenX Desktop when installation finishes.",
  },
  {
    number: "02",
    title: "Prepare a demo MT5 account",
    description:
      "Install and sign in to MetaTrader 5 with a demo account. Keep the terminal open on this computer while using the bridge.",
  },
  {
    number: "03",
    title: "Connect the bridge",
    description:
      "In Bridge Controls, enter your bridge license key and save it. Install the bridge dependencies if prompted, detect the MT5 terminal, then select Connect bridge.",
  },
  {
    number: "04",
    title: "Confirm connection status",
    description:
      "Wait for the bridge to show Connected and verify the demo account details. Automation remains subject to your account, risk limits, and authorized symbol allowlist.",
  },
];

export default function DownloadPage() {
  return (
    <main className="min-h-screen px-4 pb-24 pt-12 sm:px-6 sm:pt-16">
      <div className="mx-auto max-w-5xl">
        <section className="rounded-3xl border border-slate-800 bg-gradient-to-br from-[#111b27] via-[#101620] to-[#0d121b] p-6 shadow-2xl shadow-black/20 sm:p-10">
          <p className="text-xs font-semibold uppercase tracking-[0.2em] text-emerald-300">
            GenX Desktop · Windows
          </p>
          <h1 className="mt-4 text-4xl font-semibold tracking-tight text-white sm:text-5xl">
            Connect your demo MT5 account to GenX.
          </h1>
          <p className="mt-5 max-w-3xl text-base leading-7 text-slate-300">
            GenX Desktop includes the MT5 bridge: a local companion that
            connects your MetaTrader 5 terminal to GenX. It relays authorized
            trading instructions and position updates; your terminal must be
            running for the connection to stay active.
          </p>

          <div className="mt-8 flex flex-col gap-4 sm:flex-row sm:items-center">
            <a
              href="/downloads/Genx-1.0.8.exe"
              download="Genx-1.0.8.exe"
              className="inline-flex min-h-12 items-center justify-center rounded-xl bg-emerald-400 px-6 py-3 font-semibold text-slate-950 transition hover:bg-emerald-300"
            >
              Download GenX Desktop v1.0.8
            </a>
            <span className="text-sm text-slate-400">
              Windows installer · 125 MB
            </span>
          </div>
          <div className="mt-6 rounded-xl border border-slate-800 bg-black/20 p-4">
            <p className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Installer SHA-256
            </p>
            <code className="mt-2 block break-all font-mono text-xs leading-6 text-slate-300 sm:text-sm">
              {installerSha256}
            </code>
            <p className="mt-3 text-xs leading-5 text-amber-200/80">
              Unsigned local-test candidate using a separate app identity; it
              may install alongside an existing GenX app rather than upgrade
              it. Clean-VM MT5 detection is not yet verified. Check the SHA-256
              above before installing, and use a demo MT5 account only.
            </p>
          </div>
        </section>

        <section className="mt-12" aria-labelledby="setup-heading">
          <p className="text-xs font-semibold uppercase tracking-[0.2em] text-emerald-300">
            Quick setup
          </p>
          <h2
            id="setup-heading"
            className="mt-3 text-2xl font-semibold text-white sm:text-3xl"
          >
            From installer to connected terminal
          </h2>
          <ol className="mt-6 grid gap-4 sm:grid-cols-2">
            {steps.map((step) => (
              <li
                key={step.number}
                className="rounded-2xl border border-slate-800 bg-[#111723] p-6"
              >
                <span className="font-mono text-sm text-emerald-300">
                  {step.number}
                </span>
                <h3 className="mt-3 text-lg font-semibold text-slate-100">
                  {step.title}
                </h3>
                <p className="mt-2 text-sm leading-6 text-slate-400">
                  {step.description}
                </p>
              </li>
            ))}
          </ol>
        </section>

        <section className="mt-8 rounded-2xl border border-slate-800 bg-[#111723] p-6 sm:p-8">
          <h2 className="text-xl font-semibold text-white">How the bridge behaves</h2>
          <p className="mt-3 max-w-4xl text-sm leading-6 text-slate-400">
            The bridge authenticates to GenX and communicates with the MT5
            terminal on your computer. Disconnecting or turning automation off
            stops new entries; management updates for positions already
            mirrored continue while the bridge remains connected. The desktop
            controls are for demo accounts only. Trading carries risk, and
            software cannot guarantee a result.
          </p>
          <p className="mt-4 text-sm text-slate-400">
            Need an account first?{" "}
            <Link
              href="/register"
              className="font-medium text-emerald-300 hover:text-emerald-200"
            >
              Create a GenX account
            </Link>
            .
          </p>
        </section>
      </div>
    </main>
  );
}
