import { TournamentsShell } from "@/components/games/tournaments/TournamentsShell";

export const metadata = { title: "Tournaments — PotLuck" };

export default async function TournamentsPage({
  params,
}: {
  params: Promise<{ groupId: string }>;
}) {
  const { groupId } = await params;
  return (
    <main className="page page-narrow" style={{ paddingTop: "var(--space-8)" }}>
      <TournamentsShell groupId={groupId} />
    </main>
  );
}
