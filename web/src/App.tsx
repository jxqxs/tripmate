import { CompanionPage } from "./pages/CompanionPage";
import { JournalPage } from "./pages/JournalPage";
import { LoginPage } from "./pages/LoginPage";
import { MePage } from "./pages/MePage";
import { OverviewPage } from "./pages/OverviewPage";
import { PlanPage } from "./pages/PlanPage";
import { QuestPage } from "./pages/QuestPage";
import { RecordsPage } from "./pages/RecordsPage";
import { useTrip } from "./state/store";

export function App() {
  const { page, connected, booting, demoMode } = useTrip();
  if (booting) {
    return (
      <main className="grid min-h-screen place-items-center">
        <p className="guide">正在恢复会话…</p>
      </main>
    );
  }
  if (!connected && !demoMode) return <LoginPage />;
  if (page === "plan") return <PlanPage />;
  if (page === "quest") return <QuestPage />;
  if (page === "journal") return <JournalPage />;
  if (page === "records") return <RecordsPage />;
  if (page === "overview") return <OverviewPage />;
  if (page === "me") return <MePage />;
  return <CompanionPage />;
}
