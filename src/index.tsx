import { definePlugin } from "@decky/api";
import { staticClasses } from "@decky/ui";
import { FaMicrochip } from "react-icons/fa";

import { Panel } from "./panel";
import { installStyles } from "./styles";

export default definePlugin(() => {
  const removeStyles = installStyles();
  return {
    name: "DS5Bridge",
    titleView: <div className={staticClasses.Title}>DS5Bridge</div>,
    content: <Panel />,
    icon: <FaMicrochip />,
    onDismount() {
      removeStyles();
    },
  };
});
