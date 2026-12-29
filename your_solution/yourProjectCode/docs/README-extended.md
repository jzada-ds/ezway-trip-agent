<div dir="rtl">

# הוראות ההרצה המלאות של EzWay

[הסרטון](#הסרטון) | [הרצה עם מפתח](#הרצה-עם-מפתח) | [הרצה בלי מפתח](#הרצה-בלי-מפתח) | [לענות במילים שלך](#לענות-במילים-שלך) | [עלויות](#עלויות) | [הבדיקה הרשמית](#הבדיקה-הרשמית) | [אם משהו לא עובד](#אם-משהו-לא-עובד)

הקובץ הזה ממשיך את [עמוד הפרויקט](../README.md).

## הסרטון

https://github.com/user-attachments/assets/de2f204c-bdb0-45e9-bc85-9fdc94fa4bfe

הסרטון נמשך 24 שניות, ואפשר גם [להוריד את הקובץ](ezway.mp4). ההודעות, הפסילות והמחירים שמופיעים בו לקוחים מריצות אמיתיות ששמורות בריפו, וחלק מההודעות קוצרו.

## הרצה עם מפתח

צריך [uv](https://docs.astral.sh/uv/) ומפתח API של Anthropic. את כל הפקודות מריצים בתיקייה <code dir="ltr">your_solution/yourProjectCode</code>.

**1. התקנה והעתקת קובץ ההגדרות:**

```bash
uv sync
cp .env.example .env
```

**2. מילוי המפתח.** פותחים את <code dir="ltr">.env</code> וכותבים את המפתח אחרי <code dir="ltr">ANTHROPIC_API_KEY=</code>. הקובץ הזה לא עולה ל-git.

**3. הרצת הצוות על ארבעת התרחישים:**

```bash
uv run trip-quest budget init
uv run --env-file .env trip-quest run --billing api --model claude-haiku-5-5
```

הפקודה הראשונה פותחת פנקס הוצאות, ומספיק להריץ אותה פעם אחת. אחרי השנייה אין מה להעתיק ידנית: התוכניות ויומני הריצה נשמרים ב-<code dir="ltr">runs/</code>.

אפשר להוסיף לפקודה השנייה:

| מה מוסיפים | מה זה עושה |
|---|---|
| `--scenarios s2 s4` | מריץ רק את התרחישים האלה |
| `--arms solo` | מריץ את הסוכן היחיד עם הכלים במקום הצוות |
| `--parallel 3` | מריץ עד שלושה תרחישים במקביל |
| `--publish` | מחליף את הקבצים ב-<code dir="ltr">outputs/</code>, רק אם ה-validator הרשמי קיבל את התשובה |

## הרצה בלי מפתח

אף אחת מהפקודות האלה לא פונה למודל:

```bash
uv sync
uv run pytest
uv run trip-quest answer s4 --choose 1
uv run trip-quest pages s2
```

| פקודה | מה היא עושה |
|---|---|
| `pytest` | מריצה את כל הבדיקות |
| `answer s4 --choose 1` | בוחרת בחלופה הראשונה במקום נועה, ובודקת אותה מול הדרישות החדשות. התשובה נשמרת ב-<code dir="ltr">decisions/</code> |
| `pages s2` | יוצרת עמוד אישי לכל מטייל בתרחיש 2 |

גם [עמוד ההדגמה](../viewer/index.html) עובד בלי מפתח ובלי התקנה. מורידים את הקובץ ופותחים אותו בדפדפן.

## לענות במילים שלך

בתרחיש 4 אין פתרון, ונועה מקבלת שאלה. אפשר לענות עליה בטקסט חופשי:

```bash
uv run --env-file .env trip-quest answer s4 --text "אפשר להגדיל את התקציב ל-24,000 שקל" --billing api --model claude-haiku-5-5
```

המערכת מראה מה היא הבינה, ולא מתכננת כלום. אם היא הבינה נכון, מאשרים, ורק אז הצוות מתכנן מחדש. במקום `FOLDER` כותבים את התיקייה שהיא הדפיסה:

```bash
uv run --env-file .env trip-quest answer s4 --confirm "FOLDER" --billing api --model claude-haiku-5-5
```

## עלויות

- **יש תקרה של $10.** אפשר לקבוע תקרה אחרת ב-`TRIP_QUEST_MAX_COST_USD` בתוך <code dir="ltr">.env</code>. בקשה שעלולה לחרוג ממנה לא נשלחת.
- **ב-$3 יש עצירה אחת.** הריצה ממשיכה רק אחרי שמאשרים אותה. אם קבעת תקרה נמוכה מ-$5, העצירה היא ב-60% ממנה.
- **כדי לראות כמה הוצאת:** `uv run trip-quest budget show`
- **סוג החיוב הוא חובה.** `--billing api` מחייב את המפתח, ו-`--billing subscription` משתמש במנוי Claude אישי, ודורש התחברות נפרדת של Claude Code. אין מעבר אוטומטי ביניהם.

## הבדיקה הרשמית

ה-validator של Place IL בודק את הקבצים שהוגשו. מריצים אותו מהתיקייה הראשית של הריפו:

```bash
python -X utf8 instructions_and_data/selfValidationTool/validate.py
```

## אם משהו לא עובד

| מה רואים | מה עושים |
|---|---|
| `needs ANTHROPIC_API_KEY` | בודקים שהמפתח כתוב ב-<code dir="ltr">.env</code>, ושהפקודה כוללת `--env-file .env` |
| `No spending ledger` | מריצים `uv run trip-quest budget init` |
| `the alert level is $3.00` | ההוצאה הגיעה לעצירה של $3. מריצים `uv run trip-quest budget ack-alert`, ואז שוב את אותה פקודה |
| `is above the $10.00 cap` | הבקשה הבאה עלולה לחרוג מהתקרה. מעלים את `TRIP_QUEST_MAX_COST_USD`, אם רוצים להמשיך |
| הריצה נעצרה באמצע | ההסבר ב-[FAILURES.md](../FAILURES.md) |

</div>
