import os
import yaml


class SkillManager:
    """仅使用确定性规则路由技能，不为技能选择额外调用模型。"""

    def __init__(self, skills_dir="./skills"):
        self.skills_dir = skills_dir
        self.skills = self._load_skills()

    def _load_skills(self):
        skills = {}
        if not os.path.exists(self.skills_dir):
            return skills

        for folder_name in os.listdir(self.skills_dir):
            folder_path = os.path.join(self.skills_dir, folder_name)
            if not os.path.isdir(folder_path):
                continue

            skill_file = os.path.join(folder_path, "SKILL.md")
            if not os.path.exists(skill_file):
                continue

            try:
                with open(skill_file, "r", encoding="utf-8") as file:
                    content = file.read()
                if not content.startswith("---"):
                    continue

                parts = content.split("---", 2)
                if len(parts) < 3:
                    continue
                frontmatter = yaml.safe_load(parts[1])
                name = frontmatter.get("name")
                description = frontmatter.get("description")
                if name != folder_name:
                    print(f"[Warning] Skill name mismatch or missing in {skill_file}")
                    continue

                skills[name] = {
                    "name": name,
                    "description": description,
                    "content": parts[2].strip(),
                }
            except Exception as exc:
                print(f"[Error] Failed to load skill {skill_file}: {exc}")
        return skills

    def _rule_based_select(self, intent):
        text = (intent or "").lower()
        rules = [
            ("human_interaction", ["登录", "扫码", "刷脸", "验证码", "人脸", "密码", "口令"]),
            ("qq", ["qq"]),
            ("jd", ["京东", "jd"]),
            ("browser", ["浏览器", "网页", "网址", "chrome", "edge", "搜索"]),
            ("android_system", [
                "android", "手机", "解锁", "唤醒", "亮屏", "home", "back",
                "recents", "电源", "通知栏", "音量", "短信", "电话", "拨号",
            ]),
        ]
        for skill_name, keywords in rules:
            if skill_name in self.skills and any(keyword in text for keyword in keywords):
                return skill_name
        return None

    def select_skill(self, intent):
        selected = self._rule_based_select(intent)
        if not selected:
            return None
        print(f"[SkillManager] Selected skill by rule: {selected}")
        return self.skills[selected]["content"]


skill_manager = SkillManager()
