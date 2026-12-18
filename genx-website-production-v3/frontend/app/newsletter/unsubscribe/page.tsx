import NewsletterUnsubscribe from "@/components/NewsletterUnsubscribe";

export default function NewsletterUnsubscribePage({
  searchParams,
}: {
  searchParams: { token?: string };
}) {
  return <NewsletterUnsubscribe token={searchParams.token ?? ""} />;
}
