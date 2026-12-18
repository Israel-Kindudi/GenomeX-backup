import Link from "next/link";
import GenxLogo from "@/components/GenxLogo";

export default function AuthBranding() {
  return (
    <Link href="/" className="inline-flex max-w-full items-center gap-3">
      <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl border border-emerald-500/30 bg-emerald-500/10 max-lg:h-10 max-lg:w-10">
        <GenxLogo className="h-7 w-7 max-lg:h-6 max-lg:w-6" />
      </span>
      <span className="min-w-0">
        <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="gradient-text text-xl font-semibold leading-none">GenX</span>
          <span className="site-eyebrow inline-flex items-center gap-1.5 rounded-full border border-emerald-500/25 bg-emerald-500/[0.08] px-2 py-1 text-[8px] uppercase tracking-[0.12em] text-emerald-300 sm:text-[9px]">
            <span className="relative flex h-1.5 w-1.5 shrink-0">
              <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-60" />
              <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-emerald-400" />
            </span>
            GENX ENGINE · SECURE ACCESS
          </span>
        </span>
        <span className="site-eyebrow mt-1 block text-[9px] font-semibold uppercase tracking-[0.16em] text-slate-400 sm:text-[10px] sm:tracking-widest">
          Powered by Vortech Markets
        </span>
      </span>
    </Link>
  );
}
