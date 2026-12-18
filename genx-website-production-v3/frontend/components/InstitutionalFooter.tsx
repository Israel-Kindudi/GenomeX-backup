import Link from "next/link";
import GenxLogo from "@/components/GenxLogo";
import SectionLink from "@/components/SectionLink";

const groups = [
  {
    title: "Platform",
    links: [
      { href: "/#vision", label: "Vision" },
      { href: "/research", label: "Research" },
      { href: "/strategies", label: "Strategies" },
      { href: "/download", label: "Download GenX Desktop" },
    ],
  },
  {
    title: "Workspace",
    links: [
      { href: "/dashboard", label: "Dashboard" },
      { href: "/dashboard/billing", label: "Billing" },
      { href: "/login", label: "Sign in" },
    ],
  },
  {
    title: "Vortech Markets",
    links: [
      { href: "https://vortech.markets/about.html", label: "About Us" },
      { href: "https://vortech.markets/market-research.html", label: "Market Research" },
      { href: "https://vortech.markets/contact.html", label: "Contact" },
    ],
  },
  {
    title: "Legal",
    links: [
      { href: "https://vortech.markets/privacy-policy.html", label: "Privacy Policy" },
      { href: "https://vortech.markets/terms.html", label: "Terms & Conditions" },
      { href: "https://vortech.markets/risk-disclosure.html", label: "Risk Disclosures" },
    ],
  },
];

export default function InstitutionalFooter() {
  return (
    <footer className="institutional-footer border-t border-slate-800/80 px-6 pb-[calc(6rem+env(safe-area-inset-bottom))] pt-14">
      <div className="mx-auto max-w-7xl">
        <div className="grid grid-cols-2 gap-10 border-b border-slate-800/80 pb-10 lg:grid-cols-5">
          <div className="col-span-2 lg:col-span-1">
            <Link href="/" className="inline-flex items-center gap-2 text-lg font-semibold">
              <GenxLogo className="h-6 w-6" />
              <span className="gradient-text">GenX</span>
            </Link>
            <div className="mt-5 space-y-2 text-sm text-slate-400">
              <a href="mailto:contact@vortech.markets">contact@vortech.markets</a>
              <p>
                <a
                  href="https://wa.me/243832082287"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  +243 832 082 287
                </a>
              </p>
              <p>Kinshasa, DRC</p>
            </div>
          </div>

          <div className="col-span-1 grid content-start gap-10 lg:contents">
            {groups.slice(0, 2).map((group) => (
              <nav key={group.title} aria-label={group.title}>
                <h2 className="mb-4 text-xs font-semibold uppercase tracking-[0.16em] text-slate-300">
                  {group.title}
                </h2>
                <ul className="space-y-3 text-sm text-slate-500">
                  {group.links.map((link) => {
                    const external = link.href.startsWith("https://");
                    return (
                      <li key={link.href}>
                        {external ? (
                          <a href={link.href} target="_blank" rel="noopener noreferrer">
                            {link.label}
                          </a>
                        ) : link.href === "/#vision" ? (
                          <SectionLink href="/#vision">{link.label}</SectionLink>
                        ) : (
                          <Link href={link.href}>{link.label}</Link>
                        )}
                      </li>
                    );
                  })}
                </ul>
              </nav>
            ))}
          </div>
          <div className="col-span-1 grid content-start gap-10 lg:contents">
            {groups.slice(2).map((group) => (
              <nav key={group.title} aria-label={group.title}>
                <h2 className="mb-4 text-xs font-semibold uppercase tracking-[0.16em] text-slate-300">
                  {group.title}
                </h2>
                <ul className="space-y-3 text-sm text-slate-500">
                  {group.links.map((link) => (
                    <li key={link.href}>
                      <a href={link.href} target="_blank" rel="noopener noreferrer">
                        {link.label}
                      </a>
                    </li>
                  ))}
                </ul>
              </nav>
            ))}
          </div>
        </div>

        <p className="max-w-5xl py-6 text-xs leading-6 text-slate-500">
          Trading in financial markets involves risk, including the possible loss of all
          invested capital. Content on this platform and its associated private networks,
          including market intelligence, research, institutional insights, analytical
          models, and technology, is provided for general informational, educational, and
          analytical purposes only. It is not an offer, solicitation, individualized
          investment recommendation, or automated execution signal. Vortech Markets is a
          technology provider, strategic advisory firm, and Introducing Broker. Advisory
          services, when offered, are governed by a separate client mandate; this content
          does not create such a mandate. The firm does not provide direct custodial
          brokerage services or hold client assets. Past performance is not a reliable
          indicator of future results, and no strategy, model, or analytical tool
          guarantees future performance or prevents loss. Access to private channels and
          high-touch OTC desk execution is subject to client eligibility, risk verification,
          compliance onboarding, and separately agreed terms.
        </p>
        <div className="pt-4 text-right text-xs text-slate-500">
          © {new Date().getFullYear()} Vortech Markets. All Rights Reserved.
        </div>
      </div>
    </footer>
  );
}
