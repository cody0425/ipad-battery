# 教網中心資推組 iPad 電量監控

僅查詢「資推組平板」，不發送清查指令。GitHub Pages 公開網頁及加密資料。每次開頁都要輸入獨立查看密碼。只在信任的部署上輸入，切勿輸入 Jamf 密碼。使用後關閉分頁。

在 Settings → Pages 選 GitHub Actions。Actions repository secrets 需有 JAMF_URL（無尾斜線）、JAMF_USER、JAMF_PASSWORD 和 VIEW_PASSWORD（建議密碼管理器產生 32 位隨機英數密碼）。限用組織允許存放在 GitHub 的唯讀憑證。保護 main 及工作流程的寫入權限。若曾有舊版排程，先停用至新版上傳完成。

首次在 main 手動執行 monitor.yml，確認沒有雲端歷史後勾選初始化。之後每小時第 13、43 分排程，可能延遲。讀取舊資料失敗或群組為空時不部署。查看密碼必須保留，直接更換會無法解開歷史。首次不匯入本機歷史。App 使用事件未接上，自動同步僅提供電量。

改編自 cody0425/ipad-battery 與 cagoooo/ipad-battery-monitor，原作者授權見 LICENSE。
