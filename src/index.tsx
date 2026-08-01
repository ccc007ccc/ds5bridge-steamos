import { definePlugin, routerHook } from "@decky/api";
import { staticClasses } from "@decky/ui";
import { FaMicrochip } from "react-icons/fa";

import { FullPage, FULL_PAGE_ROUTE } from "./fullPage";
import { Panel } from "./panel";

export default definePlugin(() => {
  routerHook.addRoute(FULL_PAGE_ROUTE, FullPage);
  return {
    name: "DS5Bridge",
    titleView: <div className={staticClasses.Title}>DS5Bridge</div>,
    content: <Panel />,
    icon: <FaMicrochip />,
    onDismount() {
      routerHook.removeRoute(FULL_PAGE_ROUTE);
    },
  };
});
