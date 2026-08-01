const STYLE_ID = "ds5bridge-steamos-styles";

const CSS = `
.ds5s-root { width: 100%; min-width: 0; padding-bottom: 16px; }
.ds5s-root * { box-sizing: border-box; min-width: 0; }
.ds5s-value { color: rgba(255,255,255,.72); font-family: ui-monospace, SFMono-Regular, Consolas, monospace; overflow-wrap: anywhere; text-align: right; }
.ds5s-notice { margin: 8px 0; border-left: 3px solid #e9b44c; border-radius: 4px; background: rgba(233,180,76,.09); padding: 8px 10px; font-size: 12px; line-height: 17px; }
.ds5s-notice--error { border-left-color: #f26d78; background: rgba(242,109,120,.09); }
.ds5s-notice--success { border-left-color: #67c587; background: rgba(103,197,135,.09); }
.ds5s-helper { color: rgba(255,255,255,.64); font-size: 12px; line-height: 17px; margin: 6px 0; overflow-wrap: anywhere; }
.ds5s-progress { width: 100%; max-width: 100%; overflow: hidden; }
.ds5s-task-heading { display: flex; align-items: flex-start; gap: 8px; width: 100%; margin: 0 0 8px; }
.ds5s-task-stage { flex: 1 1 auto; font-size: 14px; line-height: 19px; overflow-wrap: anywhere; }
.ds5s-task-count { flex: 0 0 auto; color: rgba(255,255,255,.64); font: 12px/19px ui-monospace, SFMono-Regular, Consolas, monospace; }
.ds5s-progress-track { display: block; width: 100%; height: 10px; min-height: 10px; overflow: hidden; border: 1px solid rgba(255,255,255,.16); border-radius: 999px; background: rgba(0,0,0,.32); }
.ds5s-progress-fill { display: block; height: 100%; min-height: 8px; border-radius: inherit; background: #1a9fff; transition: width .2s ease; }
.ds5s-progress-fill--error { background: #f26d78; }
.ds5s-progress-fill--success { background: #67c587; }
.ds5s-task-meta { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 4px 12px; width: 100%; margin: 6px 0 8px; color: rgba(255,255,255,.64); font-size: 12px; line-height: 17px; }
.ds5s-button-content { display: inline-flex; align-items: center; justify-content: center; gap: 8px; width: 100%; line-height: 20px; }
.ds5s-button-content svg { flex: 0 0 auto; width: 16px; height: 16px; }
.ds5s-log { max-height: 240px; overflow: auto; border-radius: 4px; background: rgba(0,0,0,.28); padding: 8px; }
.ds5s-log-line { margin: 0 0 6px; white-space: pre-wrap; overflow-wrap: anywhere; font: 10px/14px ui-monospace, SFMono-Regular, Consolas, monospace; color: rgba(255,255,255,.72); }
.ds5s-danger { color: #ff9aa2; }
`;

export function installStyles(): () => void {
  document.getElementById(STYLE_ID)?.remove();
  const style = document.createElement("style");
  style.id = STYLE_ID;
  style.textContent = CSS;
  document.head.appendChild(style);
  return () => style.remove();
}
