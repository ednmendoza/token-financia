import "@/App.css";
import { BrowserRouter, Routes, Route, Navigate } from "react-router-dom";
import AppShell from "@/components/layout/AppShell";
import Dashboard from "@/pages/Dashboard";
import Ingestion from "@/pages/Ingestion";
import OtelSetup from "@/pages/OtelSetup";
import Budgets from "@/pages/Budgets";
import AnthropicSync from "@/pages/AnthropicSync";
import Integrations from "@/pages/Integrations";
import { Toaster } from "@/components/ui/sonner";

function App() {
  return (
    <div className="App">
      <BrowserRouter>
        <Routes>
          <Route path="/" element={<AppShell />}>
            <Route index element={<Dashboard />} />
            <Route path="budgets" element={<Budgets />} />
            <Route path="ingestion" element={<Ingestion />} />
            <Route path="otel-setup" element={<OtelSetup />} />
            <Route path="anthropic-sync" element={<AnthropicSync />} />
            <Route path="integrations" element={<Integrations />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </BrowserRouter>
      <Toaster position="top-right" />
    </div>
  );
}

export default App;
