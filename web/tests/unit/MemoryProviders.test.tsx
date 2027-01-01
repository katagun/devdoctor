import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mockApiFetch = vi.hoisted(() => vi.fn());

vi.mock("@/api", () => ({
  apiFetch: mockApiFetch,
}));

mockApiFetch.mockImplementation((path: string) => {
  if (path.startsWith("/memory/providers")) {
    return Promise.resolve([
      {
        id: "browsers",
        name: "Browsers",
        kind: "browser",
        status: "available",
        description: "Firefox and Chrome helper processes.",
        detail: "Tab-level attribution depends on browser support.",
        consumer_kinds: ["browser"],
      },
      {
        id: "docker",
        name: "Docker",
        kind: "docker",
        status: "available",
        description: "Docker Desktop, VM, daemon, and container helper processes.",
        detail: "/Applications/Docker.app",
        consumer_kinds: ["docker"],
      },
    ]);
  }
  if (path.startsWith("/memory")) {
    return Promise.resolve({
      scanned_at: "2026-05-07T12:00:00Z",
      hostname: "host",
      unavailable_probes: ["ps"],
      platform: "darwin",
      system: {
        total_bytes: 1000,
        available_bytes: 400,
        used_bytes: 600,
        swap_used_bytes: 0,
        compressed_bytes: 0,
        pressure: "ok",
      },
      consumers: [],
      provider_totals: [],
      suggestions: [],
    });
  }
  return Promise.resolve(null);
});

import Memory from "@/pages/Memory";

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/memory/providers"]}>
        <Routes>
          <Route path="/memory" element={children} />
          <Route path="/memory/:tab" element={children} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("Memory providers page", () => {
  beforeEach(() => {
    mockApiFetch.mockClear();
  });

  it("uses disk-style enabled copy and filters providers by search", async () => {
    const user = userEvent.setup();
    render(<Memory />, { wrapper });

    expect(await screen.findByText("2 of 2 providers enabled")).toBeInTheDocument();

    await user.type(
      screen.getByPlaceholderText("Search memory providers by name or scope..."),
      "docker",
    );

    expect(await screen.findByText("1 match")).toBeInTheDocument();
    expect(screen.getByText("Docker")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.queryByText("Browsers")).not.toBeInTheDocument();
    });
  });

  it("honors provider query params without changing stored selection", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/memory?provider=browsers"]}>
          <Routes>
            <Route path="/memory" element={<Memory />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(mockApiFetch).toHaveBeenCalledWith("/memory?provider=browsers");
      expect(screen.getByText(/Partial memory report.*ps/)).toBeVisible();
    });
  });
});

it("names the process and warns about termination before sending an action", async () => {
  const user = userEvent.setup();
  const action = {
    id: "terminate:pid:104",
    kind: "terminate_process",
    target_id: "pid:104",
    process_name: "python3",
    label: "Terminate python3 (PID 104)",
    risk: "dangerous",
    estimated_bytes: 3 * 1024 ** 3,
  };
  const original = mockApiFetch.getMockImplementation()!;
  await mockApiFetch.withImplementation(async (path: string) => {
    if (path === "/memory/actions") return { status: "ok", message: "sent TERM" };
    const result = await original(path);
    if (!result?.suggestions) return result;
    return {
      ...result,
      suggestions: [{
        id: "large-process:pid:104", title: "Large process", reason: "High memory use",
        confidence: "low", actions: [action],
      }],
    };
  }, async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/memory"]}>
          <Routes><Route path="/memory" element={<Memory />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await user.click(await screen.findByRole("button", { name: action.label }));
    expect(screen.getByText(/Unsaved work may be lost/)).toBeInTheDocument();
    const requests = () => mockApiFetch.mock.calls.filter(([path]) => path === "/memory/actions");
    expect(requests()).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "terminate" }));
    await waitFor(() => expect(requests()).toHaveLength(1));
    expect(JSON.parse(requests()[0][1].body)).toEqual({ ...action, confirmed: true });
  });
});

it("does not show a full memory bar when availability is unknown", async () => {
  const original = mockApiFetch.getMockImplementation()!;
  await mockApiFetch.withImplementation(async (path: string) => {
    const data = await original(path);
    if (!data?.system) return data;
    return {
      ...data,
      unavailable_probes: ["/proc/meminfo"],
      system: { ...data.system, pressure: "unknown", available_bytes: 0, used_bytes: 1000 },
    };
  }, async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/memory"]}>
          <Routes><Route path="/memory" element={<Memory />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/Partial memory report.*meminfo/)).toBeVisible();
    expect(screen.queryByText(/% available/)).not.toBeInTheDocument();
    expect(screen.getAllByText("—")).toHaveLength(2);
  });
});
