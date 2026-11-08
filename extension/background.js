// Service Worker（module）：只做录制。
//
// ★ 与 V2 原版的差异：删掉了归档（`ARCHIVE_PAGE` / `pageCapture` / MHTML /
// `resolvePageId` / 归档到 project 的 page）。rebuild 没有 project 与 page
// 概念，也没有归档功能 —— 留着这些代码只会让 manifest 多要一个
// `pageCapture` 权限，而权限是装扩展时给用户看的承诺。
import { initRecorder } from "./recorder/session.js";

initRecorder();
