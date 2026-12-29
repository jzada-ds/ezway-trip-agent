<div dir="rtl">

# מה קורה כשמשהו נשבר

לכל תקלה: מה המערכת עושה, ואיזו בדיקה מוכיחה את זה. בדיקה אוטומטית מוודאת שכל בדיקה שמוזכרת כאן קיימת.

## תקלות של הסוכנים

| מה נשבר | מה המערכת עושה | הבדיקה |
|---|---|---|
| `planner` מציע תוכנית שמפירה כלל | הקוד פוסל עם הראיות, `travel_agent` מנסח מה לתקן, ו-`planner` מתקן בעצמו. הקוד לא מתקן במקומו | `test_a_broken_rule_goes_back_to_the_planner_without_asking_the_auditors_model` |
| `planner` מנסה לתקן הפרה בשינוי ניסוח | נדחה. הפרה בתוכנית דורשת תוכנית חדשה | `test_a_broken_plan_can_not_be_fixed_with_words` |
| נימוק לא נכון | `auditor` פוסל עם ראיה. הנימוק מנוסח מחדש והתוכנית נשארת | `test_a_false_reason_is_reworded_and_the_plan_stays` |
| `auditor` פוסל בלי ראיה | הפסילה לא מתקבלת | `test_there_is_no_veto_without_evidence` |
| `auditor` מאשר תוכנית שמפירה כלל | הקוד גובר, והתוכנית נפסלת | `test_a_broken_rule_is_a_veto_even_if_the_model_approves` |
| שלושה סבבים בלי הסכמה | הסטטוס הוא `unresolved` ופונים לאדם. המערכת לא טוענת שהטיול בלתי אפשרי | `test_three_rounds_without_agreement_are_not_called_impossible` |
| סוכן בוחר יעד שנפסל | התשובה חוזרת אליו לפני שמשהו מתוכנן | `test_a_destination_that_was_vetoed_can_not_be_chosen` |
| סוכן ממציא מזהה | התשובה חוזרת אליו, ומזהה כזה לא נכנס לתוכנית | `test_an_unknown_id_or_another_destination_is_sent_back` `test_a_draft_with_an_invented_item_cannot_be_assembled` |

## תקלות מבחוץ

| מה נשבר | מה המערכת עושה | הבדיקה |
|---|---|---|
| תשובה נקטעת או הולכת לאיבוד | ניסיון נוסף אחד, שנשמר ונספר. אם גם הוא נכשל, הריצה נרשמת ככישלון | `test_a_cut_answer_is_asked_for_once_more_and_counted` `test_one_more_try_is_all_there_is_whatever_went_wrong` |
| מכסת המנוי נגמרת | הריצה נעצרת ולא עוברת ל-API בתשלום | `test_a_used_up_plan_is_not_asked_again` `test_subscription_never_touches_the_api_even_when_a_key_is_present` |
| ה-API עמוס | עד שלושה ניסיונות נוספים, וכל אחד עובר דרך בדיקת התקציב | `test_a_busy_api_is_asked_again_and_every_attempt_passes_the_gate` |
| בקשה שעלולה לחרוג מהתקציב | לא נשלחת | `test_request_over_the_cap_never_reaches_the_provider` |
| בקשה נכשלת בלי לדווח כמה עלתה | נספרת במחיר המרבי שלה | `test_failed_request_stays_charged` |
| פנקס העלויות פגום או חסר | המערכת מסרבת להוציא כסף ולא מתחילה מאפס | `test_damaged_ledger_blocks_spending` `test_missing_ledger_is_an_error_and_not_a_zero_balance` |
| סדרת ריצות נעצרת באמצע | אותה פקודה ממשיכה מהמקום שבו עצרה. הריצה שנקטעה נשמרת ולא נספרת | `test_a_recorded_series_goes_on_from_where_it_stopped` `test_a_run_that_was_killed_is_still_owed` |

## תרגיל חי

שתי תקלות שנגרמו בכוונה (`scripts/drill.py`), בריצות אמיתיות של הצוות על s2 עם Haiku 5.5. הן מסומנות `injected: true` ב-[drills/](drills), ולא נכנסות לשום מדידה.

| מה עשיתי | מה קרה |
|---|---|
| הרגתי את התהליך בזמן ש-`planner` ענה, ונתתי שוב את אותה פקודה | הריצה שנקטעה נשארה בלי `result.json`. הפקודה השנייה פתחה ריצה חדשה, והיא הסתיימה בתוכנית תקינה |
| שיניתי את ההצעה הראשונה של `planner` בדרך ל-`auditor`, כך שכולם משתתפים בכל פעילות | נפסלה מיד עם הראיות: 40 מדרגות לדנה, פעילויות חופפות, חריגה של 725 ש"ח בקבוצה ושל 325 ש"ח אצל רן. ההצעה הבאה של `planner` כבר לא הפרה אף כלל |

הריצה השנייה לא הגיעה לתוכנית מאושרת. אחרי התיקון `auditor` פסל נימוקים בסבב 2 ובסבב 3, והריצה הסתיימה ב-`unresolved` ובפנייה לאדם. השגיאה שהוזרקה צרכה סבב אחד מתוך שלושה.

## מה עוד יכול להשתבש

- מקור המידע היחיד הוא חבילת הנתונים. אם מחיר או שעה בה שגויים, התוכנית תהיה שגויה, ואף בדיקה כאן לא תגלה את זה.
- הקוד בודק מספרים, מזהים וכללים. את שאר הניסוח בודק `auditor`, והוא מודל שיכול לטעות.
- ריצה שנקטעה מתחילה מחדש ולא מאמצע הסבב. הקריאות שכבר בוצעו בה אבודות.

</div>
