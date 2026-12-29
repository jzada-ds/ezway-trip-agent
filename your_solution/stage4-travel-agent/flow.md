# תרשים זרימה

כל חץ בין סוכנים הוא הודעה שעוברת דרך סוכן הנסיעות ונרשמת ביומן. הקוד אוכף את הסדר ואת מגבלת הסבבים, והסוכנים מחליטים בתוכם.

```mermaid
flowchart TD
    S[תרחיש] --> TA1[travel_agent: שולח את כל היעדים לבדיקה]
    TA1 --> A1[auditor: סינון לפני הזמנה<br/>דרכון, יעד מותר, עלות מינימלית]
    A1 -->|פוסל יעדים, עם ראיות| Q{נשאר יעד פתוח?}

    Q -->|כן| TA2[travel_agent: בוחר יעד<br/>וקובע מסגרת תקציב]
    TA2 --> P[planner: תחבורה, לינה, מסלול ונימוקים]
    P --> TA3[travel_agent: מעביר לבדיקה]
    TA3 --> A2[auditor: כללים ונימוקים]
    A2 -->|אישור| F[trip_plan: feasible]
    A2 -->|פסילה בסבב 1 או 2| TA4[travel_agent: מה חוזר לתיקון?]
    TA4 -->|התוכנית, או רק הנימוקים| P
    A2 -->|פסילה בסבב 3| U[escalate בלי תוכנית<br/>unresolved, לא נכתב ל-outputs]

    Q -->|לא, ויש הוכחה| TA5[travel_agent: מדרג על מה אפשר לוותר]
    TA5 --> L[כל חלופה עוברת את אותה לולאה<br/>planner, travel_agent, auditor<br/>עם מונה סבבים משלה]
    L -->|פחות משתי חלופות עברו| U
    L -->|שתי חלופות או יותר עברו| TA6[travel_agent: מנסח שאלה אחת]
    TA6 --> A3[auditor: האם השאלה נכונה?]
    A3 -->|פסילה, עד סבב 3| TA6
    A3 -->|פסילה בסבב 3| U
    A3 -->|אישור| H[trip_plan: infeasible<br/>escalate לנועה]
```

## פסילה ותיקון, הודעה אחרי הודעה

```mermaid
sequenceDiagram
    participant A as auditor
    participant TA as travel_agent
    participant P as planner
    TA->>P: propose, סבב 1: יעד ומסגרת תקציב
    P->>TA: propose, סבב 1: תוכנית ונימוקים
    TA->>A: propose, סבב 1: לבדיקה
    A->>TA: veto, סבב 1: מה לא נכון ולפי איזו עובדה
    Note over TA: האם ההחלטה עומדת גם בלי הטעות?
    TA->>P: revise, סבב 2: התוכנית או רק הנימוקים
    P->>TA: revise, סבב 2: גרסה מתוקנת
    TA->>A: revise, סבב 2: לבדיקה חוזרת
    A->>TA: approve, סבב 2
```
