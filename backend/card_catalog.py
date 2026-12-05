"""Grounded flashcard catalog synced with AI-Study-Cards HTML pages."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StudyCard:
    topic: str
    card_id: int
    source_file: str
    q: str
    hint: str
    ans: tuple[str, ...]
    code: str

    @property
    def source_id(self) -> str:
        return f"{self.topic}:Q{self.card_id}"

    @property
    def full_text(self) -> str:
        return "\n".join([self.q, self.hint, *self.ans, self.code])


CARDS: dict[tuple[str, int], StudyCard] = {
    ("git", 1): StudyCard(
        topic="git",
        card_id=1,
        source_file="git_mobile_study.html",
        q="Git 的「四個核心區域」是什麼？一個修改從編輯到推上遠端依序經過哪些指令？",
        hint="想想看：你編輯檔案的地方、add 之後放的地方、commit 後存的地方、push 後去的地方。",
        ans=(
            "1. Working Directory（工作目錄）：電腦上實際編輯檔案的資料夾。",
            "2. Staging Area（暫存區 / Index）：透過 git add 挑選「準備打包進下次提交」的變更。",
            "3. Local Repository（本機倉庫）：透過 git commit 將暫存區永久寫成一筆版本快照（Commit）。",
            "4. Remote Repository（遠端倉庫）：透過 git push 將本機提交同步到 GitHub / GitLab。",
        ),
        code="Working --[git add]--> Staging --[git commit]--> Local Repo --[git push]--> Remote",
    ),
    ("git", 2): StudyCard(
        topic="git",
        card_id=2,
        source_file="git_mobile_study.html",
        q="git status、git diff 與 git diff --staged 分別在檢查哪個區域的變化？",
        hint="一個看總覽狀態，另外兩個分別比對「還沒 add」與「已經 add」的差異。",
        ans=(
            "git status：總覽目前所在分支、哪些檔案已修改、已暫存或未追蹤（Untracked）。",
            "git diff：比對「工作目錄 vs. 暫存區」，看你剛改好但還沒 add 的細部行數差異。",
            "git diff --staged：比對「暫存區 vs. 最新 Commit」，提交前最後確認即將打包的內容。",
        ),
        code="git status          # 看全局狀態\ngit diff            # 看「還沒 add」的改動\ngit diff --staged   # 看「已經 add、準備 commit」的改動",
    ),
    ("git", 3): StudyCard(
        topic="git",
        card_id=3,
        source_file="git_mobile_study.html",
        q="日常提交（Add → Commit → Push）流程中，為什麼要「分批小步提交」與寫好 Commit Message？",
        hint="想一想出錯要回退（revert）或同事做 Code Review 時的體驗。",
        ans=(
            "原子化提交（Atomic Commit）：每次 commit 只做一件獨立的事（例如修一個 bug 或加一個功能），出錯時才容易單獨還原，也不會讓審查者看懂困難。",
            "語意化前綴（Conventional Commits）：用 feat:（新功能）、fix:（修 Bug）、docs:（文件）、refactor:（重構），讓 git log 一目了然。",
        ),
        code='git add src/auth.js\ngit commit -m "fix: handle expired JWT token on refresh"\ngit push origin feat/auth',
    ),
    ("git", 4): StudyCard(
        topic="git",
        card_id=4,
        source_file="git_mobile_study.html",
        q="git fetch 與 git pull 有什麼差別？什麼時候建議先用 git fetch？",
        hint="一個只把遠端紀錄「抓下來看」，另一個會直接「抓下來並合併」到你目前的分支。",
        ans=(
            "git fetch：只從遠端下載最新的 commit 與分支資訊到本機（更新 origin/main），不會動到你的工作目錄，完全安全。",
            "git pull：等於 git fetch + git merge（或加上 --rebase），會直接把遠端更新合併進你目前的分支。",
            "實務建議：不確定遠端改了什麼時，先 git fetch 再用 git log HEAD..origin/main 檢查，確認沒問題再合併。",
        ),
        code="git fetch origin             # 安全下載遠端紀錄，不動目前程式碼\ngit pull --rebase origin main # 下載並將本機提交接到最新 main 之後",
    ),
    ("git", 5): StudyCard(
        topic="git",
        card_id=5,
        source_file="git_mobile_study.html",
        q="團隊開發為什麼不在 main 直接改扣？標準的 Feature Branch → Pull Request 流程怎麼走？",
        hint="讓 main 永遠保持「隨時可上線」的穩定狀態。",
        ans=(
            "核心原則：main 是穩定主幹；任何新功能或修復都必須開一條獨立分支開發，避免未完成的程式碼互相汙染。",
            "標準 5 步：1. 切到 main 並 git pull → 2. git switch -c feat/xxx 開新分支 → 3. 開發與 commit → 4. git push -u origin feat/xxx → 5. 在 GitHub 開 PR、跑 CI 測試、Code Review 通過後 Merge。",
        ),
        code="git switch main && git pull\ngit switch -c feat/study-cards\n# ... 開發與 commit ...\ngit push -u origin feat/study-cards",
    ),
    ("git", 6): StudyCard(
        topic="git",
        card_id=6,
        source_file="git_mobile_study.html",
        q="git merge 與 git rebase 在整合分支上有什麼差別？使用 rebase 的「黃金禁令」是什麼？",
        hint="一個會留下分叉與合併節點，另一個會把你的提交「重新搬家」接成一條直線。",
        ans=(
            "git merge：保留完整分支分叉歷史，並產生一個新的 Merge Commit，不改寫既有提交紀錄，最安全。",
            "git rebase：將當前分支的提交「重播」到目標分支最前面，產生乾淨的線性歷史，但會改寫 Commit Hash。",
            "⚠️ 黃金禁令：絕對不要對已經推上遠端且與他人共用的分支（如 main）做 rebase，否則會造成團隊歷史分歧。",
        ),
        code="merge:  A---B---M (保留分叉與合併節點)\n             \\ /\n              C\n\nrebase: A---B---C' (線性歷史，但 C 的 hash 會改變)",
    ),
    ("git", 7): StudyCard(
        topic="git",
        card_id=7,
        source_file="git_mobile_study.html",
        q="功能寫到一半還不能 commit，突然被要求切換分支修緊急 Bug，怎麼暫存手邊進度？",
        hint="Git 提供一個像「抽屜」的暫存堆疊功能。",
        ans=(
            "使用 git stash：把目前還沒 commit 的修改暫時收進「抽屜」，讓工作目錄恢復乾淨，就能立刻切分支修 Bug。",
            "修完切回原分支後，用 git stash pop 把剛剛收起來的修改取回並從抽屜移除（想保留備份則用 git stash apply）。",
        ),
        code='git stash push -m "WIP: navbar style"  # 收進抽屜\ngit switch main && git switch -c hotfix/login\n# ... 修完 bug 切回原分支 ...\ngit stash pop                           # 取出原進度繼續寫',
    ),
    ("git", 8): StudyCard(
        topic="git",
        card_id=8,
        source_file="git_mobile_study.html",
        q="git reset（--soft / --mixed / --hard）與 git revert 有什麼核心差別？已經 push 該用哪個？",
        hint="一個是「時光倒流抹除紀錄」，一個是「新增一筆反向操作來抵銷」。",
        ans=(
            "git reset：直接把分支指標往回移，改寫歷史（只適合尚未 push 的本機提交）：",
            "--soft：退回 commit，保留檔案與暫存區；--mixed（預設）：保留檔案但退出暫存區；--hard：連工作目錄修改一併清空（高風險）。",
            "git revert <commit>：建立一筆「新的反向 Commit」來抵銷舊提交，不改寫歷史，是已推送到共用遠端後的唯一安全解法。",
        ),
        code="git reset --soft HEAD~1   # 本機未 push：撤銷上次 commit，程式碼都還在\ngit revert a1b2c3d        # 已 push 遠端：安全新增一筆反向提交",
    ),
    ("git", 9): StudyCard(
        topic="git",
        card_id=9,
        source_file="git_mobile_study.html",
        q="發生合併衝突（Merge Conflict）時，檔案中的 <<<<<<<、=======、>>>>>>> 代表什麼？怎麼解決？",
        hint="Git 不知道要留你的版本還是對方的版本，所以把兩邊都標出來等你決定。",
        ans=(
            "標記意義：<<<<<<< HEAD 到 ======= 是你目前分支的版本；======= 到 >>>>>>> 是要合併進來的版本。",
            "標準解決 3 步：1. 打開衝突檔案，手動整理成正確結果並刪掉所有衝突標記符號 → 2. git add <已解決檔案> 告知 Git 處理完成 → 3. 執行 git commit（或 git rebase --continue）。",
        ),
        code="<<<<<<< HEAD\nconst timeout = 5000;\n=======\nconst timeout = 10000;\n>>>>>>> feat/api-retry\n# 決定留哪一個、刪掉標記後 -> git add . && git commit",
    ),
    ("git", 10): StudyCard(
        topic="git",
        card_id=10,
        source_file="git_mobile_study.html",
        q="不小心執行了 git reset --hard 或刪錯分支，Commit 看不見了還有救嗎？",
        hint="Git 本機有紀錄「HEAD 指標過去每一步移動軌跡」的暗黑日誌。",
        ans=(
            "有救！使用 git reflog：只要曾經 commit 過，Git 預設會在本機保留 HEAD 移動紀錄（約 30~90 天）。",
            "先執行 git reflog 找到刪錯前的 Commit Hash（例如 HEAD@{2}），再執行 git reset --hard <hash> 或開新分支救回即可。",
        ),
        code="git reflog                     # 查出誤刪前的 commit hash (如 9f8e7d6)\ngit switch -c rescue 9f8e7d6   # 直接在那個時間點開新分支救回",
    ),
    ("sql", 1): StudyCard(
        topic="sql",
        card_id=1,
        source_file="sql_mobile_study.html",
        q="為什麼 card_progress 要用複合主鍵 PRIMARY KEY (user_id, topic, card_id)，而不是只用 card_id 當主鍵？",
        hint="不同主題都有 Q1，多人使用時不同人也各自有自己的 Git Q1 進度。",
        ans=(
            "只用 card_id 會互相覆蓋：git 和 sql 都有 card_id = 1，如果只拿 card_id 當主鍵，標記 SQL Q1 就會蓋掉 Git Q1。",
            "三欄合起來才是唯一身分：(user_id, topic, card_id) 精準定義「哪一位使用者、在哪個主題、的哪一張卡」最多只會有一筆目前狀態。",
        ),
        code="PRIMARY KEY (user_id, topic, card_id)",
    ),
    ("sql", 4): StudyCard(
        topic="sql",
        card_id=4,
        source_file="sql_mobile_study.html",
        q="INSERT ... ON CONFLICT(user_id, topic, card_id) DO UPDATE（Upsert）做了什麼事？",
        hint="把「沒有就新增，有了就更新」合成單一原子指令。",
        ans=(
            "第一次寫入：主鍵組合不存在，直接執行 INSERT 新增一筆紀錄。",
            "重複寫入同一張卡：撞到主鍵約束時不報錯、也不重複插入，而是原地執行 DO UPDATE 改寫 status 與 updated_at。",
        ),
        code=(
            "INSERT INTO card_progress (user_id, topic, card_id, status, updated_at)\n"
            "VALUES (?, ?, ?, ?, ?)\n"
            "ON CONFLICT(user_id, topic, card_id)\n"
            "DO UPDATE SET status = excluded.status, updated_at = excluded.updated_at"
        ),
    ),
}


def get_card(topic: str, card_id: int) -> StudyCard | None:
    return CARDS.get((topic, card_id))
