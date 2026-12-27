import ReactDOM from "react-dom/client";
import { createMemoryRouter, RouterProvider } from "react-router";

import "./index.css";
import Notifications from "@/notifications";
import Actionbar from "@components/ActionBar";
import { useDeviceStore, useHidStore, useRTCStore } from "@hooks/stores";

/* Plays the Mini: same answers as jetkvm_power_button_describe(). The test changes what is on `window`.
 * The panel opens from the real menu bar, with what the Mini says it can do (rpc_video.c). */
const relay = {
  id: "D0:00:00:00:4A:20",
  kind: "relay",
  state: "hold-button",
  rssi: -48,
  battery: -1,
};
const finger = {
  id: "E0:00:00:00:7C:31",
  kind: "switchbot",
  state: "switch-mode",
  rssi: -71,
  battery: 87,
};
const locked = {
  id: "E0:00:00:00:91:32",
  kind: "switchbot",
  state: "password",
  rssi: -84,
  battery: 40,
};
const page = new URLSearchParams(location.search);
const mini = {
  phase: "idle",
  presses: 0,
  lastPress: "",
  lastSetup: "",
  button: null as null | { id: string; kind: string; battery: number },
  found: [] as object[],
  extension: "atx-power",
  ...(JSON.parse(page.get("mini") ?? "{}") as object),
};
/* delay: every answer comes that late. lose: "commands" never reach the Mini, "answers" never reach the page,
   "all": nothing gets through. */
const net = { delay: 5, lose: "" };
const next = { press: "pressed", setup: "paired", search: "found" };
const sent: string[] = [];
let pressing: ReturnType<typeof setTimeout>;

const updateStatus = {
  local: { appVersion: "0.5.0", systemVersion: "0.5.0" },
  remote: { appVersion: "0.5.1", systemVersion: "0.5.1" },
  appUpdateAvailable: true,
  systemUpdateAvailable: true,
};

function answer(method: string, params: { extensionId?: string }) {
  if (method === "getActiveExtension") return mini.extension;
  if (method === "setActiveExtension") mini.extension = params.extensionId ?? "";
  if (method === "getPowerButton") return JSON.parse(JSON.stringify(mini)) as object;
  if (method === "getUpdateStatus") return updateStatus;
  if (method === "getDevChannelState") return false;
  if (method === "searchPowerButton") {
    Object.assign(mini, { phase: "searching", found: [], lastSetup: "", lastPress: "" });
    setTimeout(() => {
      if (next.search === "found") mini.found = [locked, finger, relay];
      else Object.assign(mini, { phase: "idle", lastSetup: "nothing-found" });
    }, 800);
  }
  if (method === "pairPowerButton") {
    Object.assign(mini, { phase: "pairing", lastSetup: "", lastPress: "" });
    setTimeout(() => {
      mini.phase = "idle";
      mini.lastSetup = next.setup;
      if (next.setup !== "paired") return;
      const { id, kind, battery } = relay;
      Object.assign(mini, { button: { id, kind, battery }, found: [] });
    }, 2200);
  }
  if (method === "setATXPowerAction") {
    if (mini.phase !== "idle") throw new Error("Busy");
    mini.presses++;
    Object.assign(mini, { phase: "pressing", lastPress: "", lastSetup: "", found: [] });
    pressing = setTimeout(() => {
      Object.assign(mini, { phase: "idle", lastPress: next.press });
      if (next.press !== "pressed") return;
      // The computer needs its time to start or to shut down
      setTimeout(() => {
        const { usbState, setUsbState } = useHidStore.getState();
        setUsbState(usbState === "configured" ? "not attached" : "configured");
      }, 15000);
    }, 2200);
  }
  return null;
}

function connect() {
  const channel = Object.assign(new EventTarget(), {
    readyState: "open",
    send(text: string) {
      const { id, method, params = {} } = JSON.parse(text);
      const isCommand = !method.startsWith("get");
      if (isCommand) sent.push(params.action ?? params.id ?? method);
      if (net.lose === "all" || (isCommand && net.lose === "commands")) return;
      let reply: object;
      try {
        reply = { result: answer(method, params) };
      } catch (error) {
        reply = {
          error: { code: -32603, message: "Internal error", data: (error as Error).message },
        };
      }
      if (net.lose === "answers") return;
      const data = JSON.stringify({ jsonrpc: "2.0", id, ...reply });
      setTimeout(() => channel.dispatchEvent(new MessageEvent("message", { data })), net.delay);
    },
  });
  Object.assign(window, { channel });
  useRTCStore.setState({ rpcDataChannel: channel as unknown as RTCDataChannel });
  useDeviceStore
    .getState()
    .setCapabilities(["extensions", "power_button", "removable_storage", "wifi"]);
}
/* As devices.$id.tsx does it: nobody knows what the next Mini on this line can do. */
function disconnect() {
  useRTCStore.setState({ rpcDataChannel: null });
  useDeviceStore.getState().setCapabilities(null);
}

/* The Mini restarts. The number of the last press and its result are in its flash, "unclear" during a press. */
function restart() {
  clearTimeout(pressing);
  Object.assign(mini, {
    lastPress: mini.phase === "pressing" ? "unclear" : mini.lastPress,
    phase: "idle",
    lastSetup: "",
    found: [],
  });
  connect();
}

Object.assign(window, { sent, mini, relay, net, next, restart, connect, disconnect });
connect();
/* The settings bring the whole app with them. It draws into #root, which is hidden. */
const Settings =
  page.has("settings") && (await import("@routes/devices.$id.settings.general._index")).default;
ReactDOM.createRoot(document.getElementById("phone")!).render(
  <RouterProvider
    router={createMemoryRouter([
      {
        path: "*",
        element: (
          <div className="space-y-4 p-4">
            {Settings ? (
              <Settings checkForUpdates />
            ) : (
              <Actionbar requestFullscreen={async () => undefined} />
            )}
            <Notifications max={2} />
          </div>
        ),
      },
    ])}
  />,
);
