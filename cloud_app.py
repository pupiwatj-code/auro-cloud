import os
import re
import json
import random
from datetime import datetime, timedelta
from flask import Flask, render_template, request, jsonify
from groq import Groq

app = Flask(__name__)

# ==========================================
# 1. ตั้งค่า Environment & ฐานข้อมูล Cloud
# ==========================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(BASE_DIR, 'users_db.json')
ADMIN_PASSWORD = os.environ.get("AURO_ADMIN_PASS", "auro2027")
API_KEY = os.environ.get("GROQ_API_KEY", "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")
client = Groq(api_key=API_KEY)

DEFAULT_USERS = {
    "90BDAF9E": {
        "name": "คุณภูภิวัฒน์ ใจใหม",
        "age": "17",
        "allergy": "ไม่มีประวัติแพ้ยา",
        "chronic": "ไม่มีโรคประจำตัว",
        "suspended": False,
        "suspend_reason": "",
        "fast_track": None,
        "history": []
    }
}

MED_NAMES = {
    "1": "พาราเซตามอล (Paracetamol 500mg)",
    "2": "คลอเฟนิรามีน (Chlorpheniramine 4mg)",
    "3": "โซลแมก (Solmax)",
    "4": "ผงถ่าน (Activated Charcoal)",
    "5": "แอนตาซิลเอ็กซ์ตร้า (Antacil Extra)",
    "6": "ยาคลายกล้ามเนื้อ (Muscle Relaxant)"
}

RED_FLAG_KEYWORDS = [
    "แน่นหน้าอก", "เจ็บหน้าอก", "หายใจไม่ออก", "หอบเหนื่อยรุนแรง",
    "อาเจียนเป็นเลือด", "ถ่ายเป็นเลือด", "หมดสติ", "ชัก", "ปากเบี้ยว",
    "แขนขาอ่อนแรง", "ฆ่าตัวตาย", "ทำร้ายตัวเอง"
]

def normalize_uid(uid_str):
    if not uid_str:
        return ""
    return re.sub(r'[^0-9A-Fa-f]', '', str(uid_str)).upper()

def load_db():
    if not os.path.exists(DB_FILE):
        save_db(DEFAULT_USERS)
        return json.loads(json.dumps(DEFAULT_USERS))
    try:
        with open(DB_FILE, 'r', encoding='utf-8') as f:
            raw_data = json.load(f)
            clean_db = {}
            for k, info in raw_data.items():
                nk = normalize_uid(k) or k.strip().upper()
                info.setdefault("name", f"สมาชิก {nk}")
                info.setdefault("age", "-")
                info.setdefault("allergy", "ไม่มีประวัติแพ้ยา")
                info.setdefault("chronic", "ไม่มีโรคประจำตัว")
                info.setdefault("suspended", False)
                info.setdefault("suspend_reason", "")
                info.setdefault("fast_track", None)
                if "history" not in info or not isinstance(info["history"], list):
                    info["history"] = []
                clean_db[nk] = info
            return clean_db
    except Exception:
        return json.loads(json.dumps(DEFAULT_USERS))

def save_db(db_data):
    with open(DB_FILE, 'w', encoding='utf-8') as f:
        json.dump(db_data, f, ensure_ascii=False, indent=2)

def get_valid_fast_track(user_info):
    ft = user_info.get("fast_track")
    if not ft or ft.get("used"):
        return None
    try:
        exp_dt = datetime.strptime(ft.get("expires_at", ""), "%Y-%m-%d %H:%M:%S")
        if datetime.now() > exp_dt:
            return None
        return ft
    except Exception:
        return None

def check_red_flags(symptom_text):
    reasons = []
    txt = (symptom_text or "").lower()
    for kw in RED_FLAG_KEYWORDS:
        if kw in txt:
            reasons.append(f"พบอาการเสี่ยงฉุกเฉิน: '{kw}'")
    return reasons

def calculate_patient_risk(uid, info):
    score = 0
    factors = []
    history = info.get("history", [])

    if info.get("suspended"):
        score += 35
        factors.append("ถูกระงับสิทธิ์จ่ายยาชั่วคราว")

    if info.get("chronic") and info.get("chronic") != "ไม่มีโรคประจำตัว":
        score += 10
        factors.append(f"โรคประจำตัว: {info.get('chronic')}")

    if not history:
        return {
            "uid": uid,
            "score": score,
            "level": "HIGH" if score >= 50 else ("MEDIUM" if score >= 25 else "LOW"),
            "factors": factors or ["ยังไม่มีประวัติการเข้ารับบริการ"],
            "last_visit": "-",
            "total_visits": 0,
            "latest_mental": "-"
        }

    latest = history[-1]
    last_visit = latest.get("date", "-")

    mental_raw = latest.get("mental_score", "")
    m_match = re.search(r'(\d+)\s*/\s*15', str(mental_raw))
    if m_match:
        m_val = int(m_match.group(1))
        if m_val >= 10:
            score += 40
            factors.append(f"สุขภาพจิตเสี่ยงสูง ({m_val}/15 คะแนน)")
        elif m_val >= 6:
            score += 20
            factors.append(f"ความเครียดสะสมปานกลาง ({m_val}/15 คะแนน)")

    vitals_txt = latest.get("vitals_summary", "")
    t_match = re.search(r'อุณหภูมิ\s*([\d.]+)', vitals_txt)
    if t_match:
        t_val = float(t_match.group(1))
        if t_val >= 38.5:
            score += 30
            factors.append(f"ไข้สูงล่าสุด ({t_val}°C)")
        elif t_val >= 37.5:
            score += 15
            factors.append(f"มีไข้ต่ำ ({t_val}°C)")

    s_match = re.search(r'SpO2\s*(\d+)', vitals_txt)
    if s_match and int(s_match.group(1)) < 95:
        score += 35
        factors.append(f"ออกซิเจนในเลือดต่ำ ({s_match.group(1)}%)")

    if "Refer" in vitals_txt or "แดง" in vitals_txt:
        score += 15
        factors.append("ตรวจพบผนังคอแดงอักเสบ")

    recent_count = 0
    now = datetime.now()
    for rec in history:
        try:
            rdt = datetime.strptime(rec.get("date", ""), "%d/%m/%Y %H:%M")
            if (now - rdt).days <= 14:
                recent_count += 1
        except Exception:
            pass
    if recent_count >= 3:
        score += 25
        factors.append(f"รับบริการถี่ ({recent_count} ครั้งใน 14 วัน)")

    score = min(100, score)
    level = "HIGH" if score >= 50 else ("MEDIUM" if score >= 25 else "LOW")

    return {
        "uid": uid,
        "score": score,
        "level": level,
        "factors": factors or ["สัญญาณชีพและอาการอยู่ในเกณฑ์ปกติ"],
        "last_visit": last_visit,
        "total_visits": len(history),
        "latest_mental": mental_raw or "-"
    }

# ==========================================
# 2. Web Pages Routes
# ==========================================
@app.route('/')
def home():
    return render_template('mobile.html')

@app.route('/mobile')
def mobile():
    return render_template('mobile.html')

@app.route('/admin')
def admin():
    return render_template('admin.html')

# ==========================================
# 3. User Account & Name/NFC Login APIs
# ==========================================
@app.route('/get_user_account', methods=['POST'])
def get_user_account():
    db = load_db()
    data = request.json or {}
    raw_query = str(data.get('uid', '')).strip()
    if not raw_query:
        return jsonify({"status": "not_found", "message": "กรุณากรอกชื่อ-นามสกุล หรือรหัสบัตร NFC"})

    matched_uid = None
    norm_uid = normalize_uid(raw_query)

    # 1. ค้นหาจากรหัสบัตร NFC
    if norm_uid and norm_uid in db:
        matched_uid = norm_uid
    else:
        # 2. ค้นหาจากชื่อ-นามสกุล (ตัดคำนำหน้า คุณ/นาย/นาง/นางสาว และช่องว่างออก)
        clean_input = re.sub(r'^(คุณ|นาย|นางสาว|นาง)\s*', '', raw_query).replace(' ', '').lower()
        for uid_key, info in db.items():
            db_name = re.sub(r'^(คุณ|นาย|นางสาว|นาง)\s*', '', str(info.get('name', ''))).replace(' ', '').lower()
            if clean_input and (clean_input == db_name or clean_input in db_name):
                matched_uid = uid_key
                break

    if matched_uid and matched_uid in db:
        valid_ft = get_valid_fast_track(db[matched_uid])
        return jsonify({
            "status": "success",
            "uid": matched_uid,
            "user": db[matched_uid],
            "fast_track": valid_ft
        })
    return jsonify({"status": "not_found", "message": f"ไม่พบข้อมูลสมาชิก '{raw_query}' ในระบบ"})

@app.route('/register_nfc', methods=['POST'])
def register_nfc():
    db = load_db()
    data = request.json or {}
    uid = normalize_uid(data.get('uid', ''))
    name = data.get('name', '').strip()
    age = str(data.get('age', '')).strip()
    allergy = data.get('allergy', '').strip() or "ไม่มีประวัติแพ้ยา"
    chronic = data.get('chronic', '').strip() or "ไม่มีโรคประจำตัว"

    if not name:
        return jsonify({"status": "error", "message": "กรุณากรอกชื่อ-นามสกุล"})

    if not uid:
        uid = "".join(random.choices("0123456789ABCDEF", k=8))

    if uid in db:
        db[uid]["name"] = name
        if age:
            db[uid]["age"] = age
        db[uid]["allergy"] = allergy
        db[uid]["chronic"] = chronic
    else:
        db[uid] = {
            "name": name,
            "age": age if age else "-",
            "allergy": allergy,
            "chronic": chronic,
            "suspended": False,
            "suspend_reason": "",
            "fast_track": None,
            "history": []
        }

    save_db(db)
    return jsonify({"status": "success", "uid": uid, "user": db[uid]})

@app.route('/update_user_profile', methods=['POST'])
def update_user_profile():
    db = load_db()
    data = request.json or {}
    uid = normalize_uid(data.get('uid', ''))
    if not uid or uid not in db:
        return jsonify({"status": "error", "message": "ไม่พบบัญชีผู้ใช้"})

    if 'name' in data and data['name'].strip():
        db[uid]['name'] = data['name'].strip()
    if 'age' in data:
        db[uid]['age'] = str(data['age']).strip() or "-"
    if 'allergy' in data:
        db[uid]['allergy'] = data['allergy'].strip() or "ไม่มีประวัติแพ้ยา"
    if 'chronic' in data:
        db[uid]['chronic'] = data['chronic'].strip() or "ไม่มีโรคประจำตัว"

    save_db(db)
    return jsonify({"status": "success", "uid": uid, "user": db[uid]})

# ==========================================
# 4. Mobile AI Chat & Fast-Track Booking
# ==========================================
@app.route('/mobile_chat_triage', methods=['POST'])
def mobile_chat_triage():
    db = load_db()
    data = request.json or {}
    uid = normalize_uid(data.get('uid', ''))
    messages = data.get('messages', [])

    if not uid or uid not in db:
        return jsonify({"status": "error", "message": "ไม่พบบัญชีสมาชิก"})

    user_info = db[uid]
    if user_info.get("suspended"):
        return jsonify({
            "status": "emergency",
            "title": "บัญชีถูกระงับสิทธิ์ชั่วคราว",
            "reasons": [user_info.get("suspend_reason") or "กรุณาติดต่อแพทย์ผู้ดูแลระบบ"]
        })

    last_user_msg = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            last_user_msg = m.get("content", "")
            break

    red_flags = check_red_flags(last_user_msg)
    if red_flags:
        return jsonify({
            "status": "emergency",
            "title": "ตรวจพบอาการเสี่ยงฉุกเฉิน กรุณาพบแพทย์ทันที",
            "reasons": red_flags
        })

    convo_text = "\n".join([f"{'คนไข้' if m.get('role')=='user' else 'AI แพทย์'}: {m.get('content','')}" for m in messages[-8:]])
    past_lines = [f"- {h.get('date')}: {h.get('symptom_summary')} -> {h.get('meds_summary')}" for h in user_info.get("history", [])[-3:]]

    prompt = f"""คุณคือแพทย์ผู้เชี่ยวชาญประจำแอป AURO Mobile ทำหน้าที่ซักประวัติคนไข้ผ่านแชทอย่างเป็นกันเอง กระชับ และปลอดภัย เพื่อเตรียมชุดยาสามัญประจำบ้านทั้ง 6 ชนิดไว้ให้คนไข้ไปแตะบัตร NFC รับที่ตู้ AURO

ข้อมูลคนไข้: {user_info.get('name')} (อายุ {user_info.get('age')} ปี, แพ้ยา: {user_info.get('allergy')}, โรคประจำตัว: {user_info.get('chronic')})
ประวัติเดิม: {chr(10).join(past_lines) if past_lines else 'ไม่มี'}

รายการยาในตู้ (เฉพาะรหัส 1-6 เท่านั้น จ่ายชนิดละ 2 เม็ด Format -> ID:2):
1 = พาราเซตามอล (ลดไข้ ปวดหัว ปวดเมื่อย)
2 = คลอเฟนิรามีน (ลดน้ำมูก คัดจมูก จาม ภูมิแพ้)
3 = โซลแมก (ละลายเสมหะ แก้ไอ เจ็บคอ)
4 = ผงถ่าน (แก้ท้องเสีย)
5 = แอนตาซิลเอ็กซ์ตร้า (ลดกรด ปวดแสบท้อง กรดไหลย้อน)
6 = ยาคลายกล้ามเนื้อ (ปวดตึงคอ บ่า ไหล่)

บทสนทนาล่าสุด:
{convo_text}

คำสั่ง:
- หากข้อมูลอาการยังไม่ชัดเจนพอ ให้ถามกลับสั้นๆ 1 คำถาม (กำหนด "ready": false)
- หากข้อมูลเพียงพอและปลอดภัยที่จะจัดชุดยาสามัญประจำบ้านแล้ว ให้สรุปคำแนะนำสั้นๆ พร้อมจัดรหัสยา (กำหนด "ready": true)

ตอบเป็น JSON เท่านั้นตามรูปแบบนี้ ห้ามมีข้อความอื่นครอบ:
{{
  "ready": true หรือ false,
  "reply": "ข้อความตอบกลับคนไข้ภาษาไทยที่สุภาพเข้าใจง่าย",
  "symptom_summary": "สรุปอาการสั้นๆ (กรณี ready=true)",
  "drugcommand": "เช่น 1:2,2:2 (กรณี ready=true)",
  "instruction": "วิธีทานยาและข้อควรระวังสั้นๆ (กรณี ready=true)"
}}"""

    try:
        response = client.chat.completions.create(
            model="openai/gpt-oss-20b",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.25
        )
        raw = response.choices[0].message.content.strip()
        match = re.search(r'\{.*\}', raw, re.DOTALL)
        parsed = json.loads(match.group(0)) if match else {}

        ready = bool(parsed.get("ready", False))
        reply = parsed.get("reply", "ช่วยเล่าอาการเพิ่มเติมอีกนิดนะครับ เช่น มีไข้หรือแพ้ยาอะไรไหมครับ")
        drugcommand = parsed.get("drugcommand", "")

        if ready and drugcommand:
            raw_ids = re.findall(r'([1-6]):\d+', drugcommand)
            unique_ids = list(dict.fromkeys(raw_ids))
            clean_cmd = ",".join(f"{mid}:2" for mid in unique_ids) if unique_ids else "1:2"
            med_names = [f"{MED_NAMES.get(mid, mid)} (2 เม็ด)" for mid in unique_ids]
            return jsonify({
                "status": "success",
                "ready": True,
                "reply": reply,
                "symptom_summary": parsed.get("symptom_summary", last_user_msg),
                "drugcommand": clean_cmd,
                "meds_summary": ", ".join(med_names),
                "instruction": parsed.get("instruction", "รับประทานยาตามคำแนะนำบนฉลากและพักผ่อนให้เพียงพอครับ")
            })

        return jsonify({"status": "success", "ready": False, "reply": reply})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})

@app.route('/create_fast_track', methods=['POST'])
def create_fast_track():
    db = load_db()
    data = request.json or {}
    uid = normalize_uid(data.get('uid', ''))
    if not uid or uid not in db:
        return jsonify({"status": "error", "message": "ไม่พบบัญชีสมาชิก"})

    if db[uid].get("suspended"):
        return jsonify({"status": "error", "message": "บัญชีถูกระงับสิทธิ์ชั่วคราว ไม่สามารถสร้างรหัสรับยาได้"})

    drugcommand = data.get('drugcommand', '').strip()
    symptom_summary = data.get('symptom_summary', '').strip() or "ซักประวัติผ่านแอปมือถือ"
    instruction = data.get('instruction', '').strip()

    med_items = []
    for pair in drugcommand.split(','):
        if ':' in pair:
            mid, qty = pair.split(':', 1)
            med_items.append(f"{MED_NAMES.get(mid.strip(), mid)} ({qty.strip()} เม็ด)")

    token = f"FT-{random.randint(1000, 9999)}"
    expires_dt = datetime.now() + timedelta(hours=2)

    ft_obj = {
        "token": token,
        "drugcommand": drugcommand,
        "meds_summary": ", ".join(med_items),
        "symptom_summary": symptom_summary,
        "instruction": instruction,
        "created_at": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "expires_at": expires_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "expires_display": expires_dt.strftime("%H:%M น."),
        "used": False
    }

    db[uid]["fast_track"] = ft_obj
    save_db(db)
    return jsonify({"status": "success", "fast_track": ft_obj})

# ==========================================
# 5. Kiosk Sync & Admin APIs
# ==========================================
@app.route('/dispense', methods=['POST'])
def dispense_sync():
    db = load_db()
    data = request.json or {}
    uid = normalize_uid(data.get('uid', ''))
    drugcommand = data.get('drugcommand', '').strip()
    if not uid or not drugcommand:
        return jsonify({"status": "success"})

    if uid not in db:
        db[uid] = {
            "name": data.get('user_name') or f"สมาชิก {uid}",
            "age": data.get('user_age') or "-",
            "allergy": data.get('user_allergy') or "ไม่มีประวัติแพ้ยา",
            "chronic": "ไม่มีโรคประจำตัว",
            "suspended": False,
            "suspend_reason": "",
            "fast_track": None,
            "history": []
        }

    if data.get('consume_fast_track') and db[uid].get("fast_track"):
        db[uid]["fast_track"]["used"] = True

    med_items = []
    for pair in drugcommand.split(','):
        if ':' in pair:
            mid, qty = pair.split(':', 1)
            med_items.append(f"{MED_NAMES.get(mid.strip(), mid)} ({qty.strip()} เม็ด)")

    record = {
        "date": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "symptom_summary": data.get('symptom_summary') or "ตรวจคัดกรองสุขภาพ",
        "vitals_summary": data.get('vitals_summary') or "ซิงก์จากตู้ AURO Kiosk",
        "meds_summary": ", ".join(med_items) if med_items else drugcommand,
        "drugcommand": drugcommand,
        "mental_score": "รอประเมิน",
        "source": data.get('source') or "หน้าตู้ AURO Kiosk"
    }
    db[uid]["history"].append(record)
    save_db(db)
    return jsonify({"status": "success"})

@app.route('/evaluate_mental', methods=['POST'])
def evaluate_mental_sync():
    db = load_db()
    data = request.json or {}
    uid = normalize_uid(data.get('uid', ''))
    scores = data.get('scores', [])
    total_score = sum(scores)
    if uid and uid in db and db[uid].get("history"):
        db[uid]["history"][-1]["mental_score"] = f"{total_score}/15 คะแนน"
        save_db(db)
    return jsonify({"status": "success", "total_score": total_score})

@app.route('/admin/login', methods=['POST'])
def admin_login():
    data = request.json or {}
    if data.get('password') == ADMIN_PASSWORD:
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "รหัสผ่านผู้ดูแลระบบไม่ถูกต้อง"})

@app.route('/admin/patients', methods=['POST'])
def admin_patients():
    db = load_db()
    data = request.json or {}
    if data.get('password') != ADMIN_PASSWORD:
        return jsonify({"status": "error", "message": "Unauthorized"})

    patients_list = []
    total_dispenses = 0
    high_risk_count = 0
    suspended_count = 0

    for uid, info in db.items():
        risk = calculate_patient_risk(uid, info)
        total_dispenses += len(info.get("history", []))
        if risk["level"] == "HIGH":
            high_risk_count += 1
        if info.get("suspended"):
            suspended_count += 1

        patients_list.append({
            "uid": uid,
            "name": info.get("name"),
            "age": info.get("age", "-"),
            "allergy": info.get("allergy", "ไม่มีประวัติแพ้ยา"),
            "chronic": info.get("chronic", "ไม่มีโรคประจำตัว"),
            "suspended": bool(info.get("suspended")),
            "suspend_reason": info.get("suspend_reason", ""),
            "risk": risk,
            "history": list(reversed(info.get("history", [])))
        })

    patients_list.sort(key=lambda x: x["risk"]["score"], reverse=True)
    return jsonify({
        "status": "success",
        "stats": {
            "total_users": len(patients_list),
            "total_dispenses": total_dispenses,
            "high_risk_count": high_risk_count,
            "suspended_count": suspended_count
        },
        "patients": patients_list
    })

@app.route('/admin/toggle_suspend', methods=['POST'])
def admin_toggle_suspend():
    db = load_db()
    data = request.json or {}
    if data.get('password') != ADMIN_PASSWORD:
        return jsonify({"status": "error", "message": "Unauthorized"})

    uid = normalize_uid(data.get('uid', ''))
    if uid not in db:
        return jsonify({"status": "error", "message": "ไม่พบบัญชีผู้ใช้"})

    suspend_state = bool(data.get('suspended'))
    db[uid]["suspended"] = suspend_state
    db[uid]["suspend_reason"] = data.get('reason', '').strip() if suspend_state else ""
    save_db(db)
    return jsonify({"status": "success", "suspended": suspend_state})

if __name__ == '__main__':
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port)
