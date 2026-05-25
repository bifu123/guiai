import os
import yaml
import json
import re
from gui_vl import vlm


class SkillManager:
    def __init__(self, skills_dir="./skills"):
        self.skills_dir = skills_dir
        self.skills = self._load_skills()

    def _load_skills(self):
        skills = {}
        if not os.path.exists(self.skills_dir):
            return skills

        for folder_name in os.listdir(self.skills_dir):
            folder_path = os.path.join(self.skills_dir, folder_name)
            if os.path.isdir(folder_path):
                skill_file = os.path.join(folder_path, "SKILL.md")
                if os.path.exists(skill_file):
                    try:
                        with open(skill_file, 'r', encoding='utf-8') as f:
                            content = f.read()

                        # Parse YAML frontmatter
                        if content.startswith('---'):
                            parts = content.split('---', 2)
                            if len(parts) >= 3:
                                frontmatter = yaml.safe_load(parts[1])
                                markdown_content = parts[2].strip()

                                name = frontmatter.get('name')
                                description = frontmatter.get('description')

                                if name and name == folder_name:
                                    skills[name] = {
                                        "name": name,
                                        "description": description,
                                        "content": markdown_content
                                    }
                                else:
                                    print(f"[Warning] Skill name mismatch or missing in {skill_file}")
                    except Exception as e:
                        print(f"[Error] Failed to load skill {skill_file}: {e}")
        return skills

    def _rule_based_select(self, intent):
        """在模型选择前做轻量关键词兜底，避免关键系统技能被漏选。"""
        text = (intent or "").lower()

        android_keywords = [
            "android", "手机", "屏幕", "解锁", "唤醒", "亮屏",
            "home", "back", "recents", "电源", "通知栏",
            "音量", "短信", "电话", "拨号"
        ]
        if any(k in text for k in android_keywords) and "android_system" in self.skills:
            return "android_system"

        return None

    def select_skill(self, intent):
        if not self.skills:
            return None

        # 先尝试规则兜底，命中后直接返回
        rule_selected = self._rule_based_select(intent)
        if rule_selected:
            print(f"[SkillManager] Selected skill by rule: {rule_selected}")
            return self.skills[rule_selected]["content"]

        skill_descriptions = []
        for name, skill in self.skills.items():
            skill_descriptions.append(f"- {name}: {skill['description']}")

        skills_list_str = "\n".join(skill_descriptions)

        prompt = f"""
请根据用户的任务意图，从以下可用技能中选择一个最相关的技能。

【用户意图】:
{intent}

【可用技能】:
{skills_list_str}

请判断哪个技能最适合完成该任务。
如果找到合适的技能，请严格输出 JSON 格式：
{{
    "selected_skill": "技能名称"
}}

如果没有合适的技能，请严格输出 JSON 格式：
{{
    "selected_skill": "none"
}}
"""

        response_text = None

        # 优先使用文本 LLM 做技能匹配，避免视觉模型对占位图的尺寸限制问题
        try:
            from gui_llm import llm
            response = llm.invoke(prompt)
            response_text = response.content if hasattr(response, "content") else str(response)
        except Exception as e:
            print(f"[SkillManager] Text LLM unavailable, fallback to VLM: {e}")

        # 文本 LLM 不可用时，回退到视觉模型默认分支（不传 1x1 占位图）
        if not response_text:
            try:
                response_text = vlm(prompt)
            except Exception as e:
                print(f"[SkillManager] Error selecting skill: {e}")
                return None

        try:
            if "```json" in response_text:
                json_str = response_text.split("```json")[1].split("```")[0].strip()
            elif "```" in response_text:
                json_str = response_text.split("```")[1].split("```")[0].strip()
            else:
                json_str = response_text.strip()

            match = re.search(r'\{.*\}', json_str, re.DOTALL)
            if match:
                result = json.loads(match.group())
                selected = result.get("selected_skill")
                if selected and selected in self.skills:
                    print(f"[SkillManager] Selected skill: {selected}")
                    return self.skills[selected]["content"]

            print("[SkillManager] No specific skill selected.")
            return None
        except Exception as e:
            print(f"[SkillManager] Error parsing selected skill: {e}")
            return None


skill_manager = SkillManager()
