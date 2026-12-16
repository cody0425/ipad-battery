# 教網中心資推組 iPad 電量監控

僅查詢「資推組平板」，不發送清查指令。GitHub Pages 公開網頁及加密資料。每次開頁都要輸入獨立查看密碼。只在信任的部署上輸入，切勿輸入 Jamf 密碼。使用後關閉分頁。

在 Settings → Pages 選 GitHub Actions。Actions repository secrets 需有 JAMF_URL（無尾斜線）、JAMF_USER、JAMF_PASSWORD 和 VIEW_PASSWORD（建議密碼管理器產生 32 位隨機英數密碼）。限用組織允許存放在 GitHub 的唯讀憑證。保護 main 及工作流程的寫入權限。若曾有舊版排程，先停用至新版上傳完成。

首次在 main 手動執行 monitor.yml，確認沒有雲端歷史後勾選初始化。之後每小時第 13、43 分排程，可能延遲。讀取舊資料失敗或群組為空時不部署。查看密碼必須保留，直接更換會無法解開歷史。首次不匯入本機歷史。App 使用事件未接上，自動同步僅提供電量。

改編自 cody0425/ipad-battery 與 cagoooo/ipad-battery-monitor，原作者授權見 LICENSE。

## 主動清查
預設關閉。Run workflow 選 check，填入群組內行動裝置數字 ID 可只檢查命令歷史。single 對指定一台測試，略過三小時門檻。以上都保留同步與發布，請勿勾首次初始化。確認 Jamf 歷史完成後才將 Actions 的 Repository variable AUTO_INVENTORY 設為 1。設 0 即停用後續排程的主動清查。

排程僅處理上次清查超過三小時的群組成員，略過有待處理命令者。六小時間隔依最近成功發布的加密紀錄計算，若發布中斷可能未保存。管理指令使用 Jamf 已標為棄用的 Classic UpdateInventory。API 不支援或無權讀取歷史會停止該輪主動清查，電量同步仍可成功。請查看「主動清查」摘要及 Jamf 歷史。python -B test_inventory.py 可離線測試。
