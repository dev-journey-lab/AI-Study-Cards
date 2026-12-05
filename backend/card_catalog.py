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
