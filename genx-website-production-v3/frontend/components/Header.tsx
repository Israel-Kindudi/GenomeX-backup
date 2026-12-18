"use client";

import Link from "next/link";
import GenxLogo from "@/components/GenxLogo";
import MarketTicker from "@/components/MarketTicker";
import { useEffect, useState, type MouseEvent } from "react";
import { usePathname } from "next/navigation";
import { isAuthenticated, clearToken, isAdmin } from "@/lib/auth";
import { scrollToSection } from "@/lib/scrollToSection";
import { scrollToTop } from "@/lib/scrollToTop";

export default function Header() {
  const pathname = usePathname();
  const [loggedIn, setLoggedIn] = useState(false);
  const [admin, setAdmin] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [floating, setFloating] = useState(false);

  // On the home page, "/#pricing" scrolls smoothly instead of jumping; elsewhere Link navigates normally.
  const handleAnchorClick = (event: React.MouseEvent<HTMLAnchorElement>, href: string) => {
    if (pathname !== "/" || !href.startsWith("/#")) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
    const id = href.slice(2);
    if (scrollToSection(id)) {
      event.preventDefault();
      window.history.pushState(null, "", href);
    }
  };

  const handleDashboardClick = (event: MouseEvent<HTMLAnchorElement>) => {
    if (
      pathname !== "/dashboard" ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey ||
      event.button !== 0
    ) {
      return;
    }

    event.preventDefault();
    scrollToTop();
  };

  useEffect(() => {
    setLoggedIn(isAuthenticated());
    setAdmin(isAdmin());
  }, [pathname]);

  useEffect(() => {
    let frame = 0;
    const initialY = window.scrollY;
    setFloating(initialY > 40);

    const updateHeader = () => {
      if (frame) return;
      frame = requestAnimationFrame(() => {
        const currentY = window.scrollY;
        setFloating((current) =>
          current ? currentY > 10 : currentY > 40
        );
        frame = 0;
      });
    };

    window.addEventListener("scroll", updateHeader, { passive: true });
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("scroll", updateHeader);
    };
  }, []);

  const links = [
    { href: "/#vision", label: "Vision" },
    { href: "/research", label: "Research" },
    { href: "/strategies", label: "Strategies" },
    { href: "/download", label: "Download" },
    { href: "/#pricing", label: "Pricing" },
  ];

  const isActive = (href: string) =>
    pathname === href || (href !== "/" && href !== "/#pricing" && pathname.startsWith(`${href}/`));
  const isDashboard = pathname.startsWith("/dashboard");

  return (
    <>
      <MarketTicker />
      <nav
        className={isDashboard
          ? "fixed left-0 top-[var(--market-ticker-height)] z-[100] h-[var(--navbar-height)] w-full border-b border-slate-800/80 bg-[#0B0F17]/95 px-2 shadow-xl shadow-black/30 backdrop-blur-xl"
          : `site-navbar ${floating ? "site-navbar--floating" : ""}`}
      >
      <div className={`mx-auto flex max-w-7xl items-center justify-between gap-5 px-4 py-3 md:px-6 ${isDashboard ? "h-full" : ""}`}>
        <div className="flex min-w-0 shrink-0 flex-col items-start">
          <Link href="/" className="flex items-center gap-3 font-semibold">
            <span className="flex h-10 w-10 items-center justify-center rounded-xl border border-emerald-500/20 bg-emerald-500/10">
              <GenxLogo className="h-6 w-6" />
            </span>
            <span className="gradient-text text-lg">GenX</span>
          </Link>
          <span className="site-eyebrow ml-[3.25rem] -mt-1 text-[8px] font-semibold uppercase tracking-[0.12em] text-slate-400 sm:text-[9px]">
            Powered by Vortech Markets
          </span>
        </div>

        <div className={`hidden items-center gap-1 ${loggedIn ? "lg:flex" : "md:flex"}`}>
          {links.map((l) => (
            <Link
              key={l.href}
              href={l.href}
              onClick={(event) => handleAnchorClick(event, l.href)}
              className={`rounded-full px-3 py-2 text-sm text-slate-400 transition-colors hover:text-slate-100 ${
                isActive(l.href)
                  ? "bg-emerald-500/10 text-emerald-300 ring-1 ring-inset ring-emerald-500/20"
                  : ""
              }`}
            >
              {l.label}
            </Link>
          ))}

          {loggedIn ? (
            <>
              <Link
                href="/dashboard"
                onClick={handleDashboardClick}
                className="btn-primary px-4 py-2 text-sm hover:text-slate-100"
              >
                Dashboard →
              </Link>
              <Link
                href="/dashboard/billing"
                className={`rounded-full px-3 py-2 text-sm transition-colors hover:text-slate-100 ${
                  isActive("/dashboard/billing")
                    ? "text-emerald-300"
                    : "text-slate-400"
                }`}
              >
                Billing
              </Link>
              {admin && (
                <Link
                  href="/dashboard/users"
                  className={`rounded-full px-3 py-2 text-sm transition-colors hover:text-slate-100 ${
                    isActive("/dashboard/users")
                      ? "text-emerald-300"
                      : "text-slate-400"
                  }`}
                >
                  Users
                </Link>
              )}
              <button
                onClick={() => {
                  clearToken();
                  setLoggedIn(false);
                  window.location.replace("/login");
                }}
                className="rounded-full px-3 py-2 text-sm text-slate-400 transition-colors hover:text-slate-100"
              >
                Sign out
              </button>
            </>
          ) : (
            <Link href="/login" className="btn-primary ml-4 px-4 py-2 text-sm hover:text-slate-100">
              Get Started →
            </Link>
          )}
        </div>

        <button
          type="button"
          aria-label={mobileOpen ? "Close navigation menu" : "Open navigation menu"}
          aria-expanded={mobileOpen}
          aria-controls="mobile-site-navigation"
          className={`relative flex h-11 w-11 shrink-0 items-center justify-center rounded-lg border border-slate-800 bg-[#111723] text-slate-300 transition-colors hover:border-slate-700 hover:text-slate-100 ${loggedIn ? "lg:hidden" : "md:hidden"}`}
          onClick={() => setMobileOpen(!mobileOpen)}
        >
          <span
            aria-hidden="true"
            className={`absolute h-0.5 w-5 rounded-full bg-current transition-transform duration-300 ease-out ${
              mobileOpen ? "rotate-45" : "-translate-y-[3px]"
            }`}
          />
          <span
            aria-hidden="true"
            className={`absolute h-0.5 w-5 rounded-full bg-current transition-transform duration-300 ease-out ${
              mobileOpen ? "-rotate-45" : "translate-y-[3px]"
            }`}
          />
        </button>
      </div>

      <div
        id="mobile-site-navigation"
        aria-hidden={!mobileOpen}
        data-open={mobileOpen}
        style={{ gridTemplateRows: mobileOpen ? "1fr" : "0fr" }}
        className={`mobile-site-navigation absolute left-0 right-0 top-full grid ${
          mobileOpen ? "translate-y-0 opacity-100" : "pointer-events-none -translate-y-1 opacity-0"
        } ${
          floating && mobileOpen ? "mobile-site-navigation--floating" : ""
        } ${loggedIn ? "lg:hidden" : "md:hidden"}`}
      >
        <div className="mobile-site-navigation-clip">
          <div className="mobile-site-navigation-panel">
            <div>
              {links.map((l, index) => (
                <Link
                  key={l.href}
                  href={l.href}
                  tabIndex={mobileOpen ? 0 : -1}
                  className={`flex h-12 items-center px-3 py-2 text-sm text-slate-300 transition-colors hover:text-slate-100 ${
                    isActive(l.href) ? "text-emerald-300" : ""
                  } ${index < links.length - 1 ? "border-b border-slate-800/80" : ""}`}
                  onClick={(event) => {
                    handleAnchorClick(event, l.href);
                    setMobileOpen(false);
                  }}
                >
                  {l.label}
                </Link>
              ))}
            </div>
            {loggedIn ? (
              <div className="mt-3">
                <Link
                  href="/dashboard"
                  tabIndex={mobileOpen ? 0 : -1}
                  className="block border-b border-slate-800/70 px-3 py-3 text-sm text-emerald-300 transition-colors hover:text-slate-100"
                  onClick={(event) => {
                    handleDashboardClick(event);
                    setMobileOpen(false);
                  }}
                >
                  Dashboard →
                </Link>
                <Link
                  href="/dashboard/billing"
                  tabIndex={mobileOpen ? 0 : -1}
                  className="block border-b border-slate-800/70 px-3 py-3 text-sm text-slate-400 transition-colors hover:text-slate-100"
                  onClick={() => setMobileOpen(false)}
                >
                  Billing
                </Link>
                {admin && (
                  <Link
                    href="/dashboard/users"
                    tabIndex={mobileOpen ? 0 : -1}
                    className="block border-b border-slate-800/70 px-3 py-3 text-sm text-slate-400 transition-colors hover:text-slate-100"
                    onClick={() => setMobileOpen(false)}
                  >
                    Users
                  </Link>
                )}
                <button
                  tabIndex={mobileOpen ? 0 : -1}
                  onClick={() => {
                    clearToken();
                    setLoggedIn(false);
                    setMobileOpen(false);
                    window.location.replace("/login");
                  }}
                  className="block px-3 py-3 text-left text-sm text-slate-400 transition-colors hover:text-slate-100"
                >
                  Sign out
                </button>
              </div>
            ) : (
              <div className="mt-3 flex justify-center">
                <Link
                  href="/login"
                  tabIndex={mobileOpen ? 0 : -1}
                  className="btn-primary inline-flex items-center justify-center px-5 py-2.5 text-sm"
                  onClick={() => setMobileOpen(false)}
                >
                  Get Started →
                </Link>
              </div>
            )}
          </div>
        </div>
      </div>
        </nav>
    </>
  );
}