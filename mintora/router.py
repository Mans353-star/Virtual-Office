"""Deterministic task classification and dynamic execution planning."""
from dataclasses import dataclass

OFFICE_TERMS = {
"software-engineering": ["برمجة","تطبيق","كود","موقع","api","python","react","software","code","bug","تطوير"],
"general-engineering": ["هندسة","cad","دائرة","كهرباء","ميكانيكا","structural","circuit"],
"editing-design": ["تصميم","صورة","فيديو","مونتاج","تحرير","ffmpeg","logo","design"],
"hr-escalation": ["موارد بشرية","توظيف","موظف","تصعيد","hr","conflict","نزاع"],
"research-studies": ["بحث","دراسة","مصادر","مراجع","research","تحليل علمي"],
"strategic-planning": ["استراتيجية","خطة","roadmap","kpi","feasibility","تخطيط"],
"quality-assurance": ["اختبار","جودة","تدقيق","qa","audit","pytest","coverage"],
"legal-compliance": ["قانون","عقد","امتثال","سياسة","legal","compliance","تشريع"],
"finance-accounting": ["مالية","محاسبة","ميزانية","فاتورة","ledger","accounting","ضريبة"],
"marketing-content": ["تسويق","محتوى","اعلان","seo","marketing","social media","نشر"],
"customer-support": ["عميل","دعم","شكوى","تذكرة","support","ticket"],
"cybersecurity": ["أمن سيبراني","اختراق","ثغرة","حماية","security","vulnerability","penetration"],
"innovation-rnd": ["ابتكار","فكرة","نموذج أولي","prototype","r&d","innovation"],
"operations-project-management": ["مشروع","تشغيل","جدول","مهام","sla","operations","project management"]}
COMPLEX_TERMS = ["معمارية","architecture","منصة كاملة","production","إنتاجي","migration","ترحيل","تكامل","integration","أمن","security","قانون","legal","مالي","financial","متعدد","multi-step","استراتيجية","strategy"]
@dataclass
class RouteDecision:
    office_slug: str | None
    confidence: float
    unclassified: bool
    reason: str
    complexity: str = "medium"
    agent_count: int = 3
    bypass_manager: bool = False

def route_task(title: str, description: str = "") -> RouteDecision:
    text=(title+" "+description).lower()
    scores={slug:sum(term.lower() in text for term in terms) for slug,terms in OFFICE_TERMS.items()}
    best=max(scores,key=scores.get); score=scores[best]
    ties=sum(v==score and v>0 for v in scores.values())>1
    if score==0:
        return RouteDecision("hr-escalation",0.0,True,"No office matched; internal manager classification required.","medium",3,False)
    confidence=min(.98,.55+.12*score+.025*max(0,score-1))
    if ties: confidence=min(confidence,.70)
    complexity_hits=sum(term in text for term in COMPLEX_TERMS)
    long_task=len(description)>2500 or len(text)>3500
    if complexity_hits>=2 or long_task:
        complexity,count="complex",7
    elif complexity_hits==1 or len(description)>500:
        complexity,count="medium",4
    else:
        complexity,count="simple",2
    bypass=complexity=="simple" and confidence>=.85 and not ties
    reason=(f"Office={best}; confidence={confidence:.2f}; complexity={complexity}; "
            f"agents={count}; manager_bypass={bypass}; ties={ties}.")
    return RouteDecision(best,confidence,ties,reason,complexity,count,bypass)
