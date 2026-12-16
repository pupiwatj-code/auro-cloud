import os
import re
import json
import random
import urllib.request
from datetime import datetime, timedelta
from flask import Flask, render_template, request, jsonify
from groq import Groq

app = Flask(__name__)

# ==========================================
# ตั้งค่า API Keys
# ==========================================
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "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")
JSONBIN_BIN_ID = os.environ.get("JSONBIN_BIN_ID", "6b2213a01b791d55a1f715ec")
JSONBIN_API_KEY = os.environ.get("JSONBIN_API_KEY", "$2a$10$BcT5bHwLKRCqEIUmVxB.t.HpdacpP4J55IBWr.zXl3zJx1DfrOvsG")
ADMIN_PASSWORD = os.environ.get("AURO_ADMIN_PASS", "auro2027")

client = Groq(api_key=GROQ_API_KEY)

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

# ==========================================
# Cloud Database Helper (JSONBin.io)
# ==========================================
def normalize_uid(uid_str):
    if not uid_str:
        return ""
    return re.sub(r'[^0-9A-Fa-f]', '', str(uid_str)).upper()

def load_cloud_db():
    url = f"https://api.jsonbin.io/v3/b/{JSONBIN_BIN_ID}/latest"
    req = urllib.request.Request(url, headers={
        "X-Master-Key": JSONBIN_API_KEY,
        "X-Bin-Meta": "false"
    })
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            if not data or not isinstance(data, dict):
                save_cloud_db(DEFAULT_USERS)
                return json.loads(json.dumps(DEFAULT_USERS))
            for k, info in data.items():
                info.setdefault("name", f"สมาชิก {k}")
                info.setdefault("age", "-")
                info.setdefault("allergy", "ไม่มีประวัติแพ้ยา")
                info.setdefault("chronic", "ไม่มีโรคประจำตัว")
                info.setdefault("suspended", False)
                info.setdefault("suspend_reason", "")
                info.setdefault("fast_track", None)
                info.setdefault("history", [])
            return data
    except Exception as e:
        print(f"Cloud DB Load Error: {e}")
        return json.loads(json.dumps(DEFAULT_USERS))

def save_cloud_db(db_data):
    url = f"https://api.jsonbin.io/v3/b/{JSONBIN_BIN_ID}"
    payload = json.dumps(db_data, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=payload, method='PUT', headers={
        "Content-Type": "application/json",
        "X-Master-Key": JSONBIN_API_KEY
    })
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
    except Exception as e:
        print(f"Cloud DB Save Error: {e}")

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

def check_dispense_cooldown(user_info, drugcommand):
    history = user_info.get("history", [])
    if not history:
        return None
    requested_ids = set(re.findall(r'([1-6]):\d+', drugcommand))
    if not requested_ids:
        return None
    now = datetime.now()
    for rec in reversed(history[-5:]):
        try:
            rec_dt = datetime.strptime(rec.get("date", ""), "%d/%m/%Y %H:%M")
            diff_hours = (now - rec_dt).total_seconds() / 3600.0
            if diff_hours < 4.0:
                prev_ids = set(re.findall(r'([1-6]):\d+', rec.get("drugcommand", "")))
                overlap = requested_ids.intersection(prev_ids)
                if overlap:
                    names = [MED_NAMES.get(i, f"ยาเบอร์ {i}") for i in overlap]
                    remain_mins = int((4.0 - diff_hours) * 60)
                    return f"คุณเพิ่งรับ {', '.join(names)} ไปเมื่อไม่นานนี้ กรุณารออีกประมาณ {remain_mins} นาที"
        except Exception:
            continue
    return None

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
        return {"uid": uid, "score": score, "level": "HIGH" if score >= 50 else ("MEDIUM" if score >= 25 else "LOW"), "factors": factors or ["ยังไม่มีประวัติการเข้ารับบริการ"], "last_visit": "-", "total_visits": 0, "latest_mental": "-"}

    latest = history[-1]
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
    if t_match and float(t_match.group(1)) >= 38.5:
        score += 30
        factors.append(f"ไข้สูงล่าสุด ({t_match.group(1)}°C)")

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
    return {"uid": uid, "score": score, "level": level, "factors": factors or ["สัญญาณชีพและอาการอยู่ในเกณฑ์ปกติ"], "last_visit": latest.get("date", "-"), "total_visits": len(history), "latest_mental": mental_raw or "-"}

# ==========================================
# Web Pages
# ==========================================
@app.route('/')
@app.route('/mobile')
def mobile_page():
    return render_template('mobile.html')

@app.route('/admin')
def admin_page():
    return render_template('admin.html')

# ==========================================
# API สำหรับ Mobile & Admin & Kiosk Sync
# ==========================================
@app.route('/get_user_account', methods=['POST'])
def get_user_account():
    db = load_cloud_db()
    uid = normalize_uid((request.json or {}).get('uid', ''))
    if uid and uid in db:
        return jsonify({"status": "success", "uid": uid, "user": db[uid], "fast_track": get_valid_fast_track(db[uid])})
    return jsonify({"status": "not_found", "message": "ไม่พบรหัสสมาชิกนี้ในระบบ"})

@app.route('/register_nfc', methods=['POST'])
def register_nfc():
    db = load_cloud_db()
    data = request.json or {}
    uid = normalize_uid(data.get('uid', ''))
    name = data.get('name', '').strip()
    if not uid or not name:
        return jsonify({"status": "error", "message": "กรุณากรอกข้อมูลให้ครบ"})
    db[uid] = {
        "name": name,
        "age": str(data.get('age', '-')).strip() or "-",
        "allergy": data.get('allergy', '').strip() or "ไม่มีประวัติแพ้ยา",
        "chronic": data.get('chronic', '').strip() or "ไม่มีโรคประจำตัว",
        "suspended": False,
        "suspend_reason": "",
        "fast_track": None,
        "history": db.get(uid, {}).get("history", [])
    }
    save_cloud_db(db)
    return jsonify({"status": "success", "uid": uid, "user": db[uid]})

@app.route('/update_user_profile', methods=['POST'])
def update_user_profile():
    db = load_cloud_db()
    data = request.json or {}
    uid = normalize_uid(data.get('uid', ''))
    if not uid or uid not in db:
        return jsonify({"status": "error", "message": "ไม่พบบัญชี"})
    for k in ['name', 'age', 'allergy', 'chronic']:
        if k in data and str(data[k]).strip():
            db[uid][k] = str(data[k]).strip()
    save_cloud_db(db)
    return jsonify({"status": "success", "uid": uid, "user": db[uid]})

@app.route('/api/sync/push_record', methods=['POST'])
def sync_push_record():
    db = load_cloud_db()
    data = request.json or {}
    uid = normalize_uid(data.get('uid', ''))
    if not uid:
        return jsonify({"status": "error"})
    if uid not in db:
        db[uid] = {
            "name": data.get('user_name', f"สมาชิก {uid}"),
            "age": data.get('user_age', '-'),
            "allergy": data.get('user_allergy', 'ไม่มีประวัติแพ้ยา'),
            "chronic": "ไม่มีโรคประจำตัว",
            "suspended": False,
            "suspend_reason": "",
            "fast_track": None,
            "history": []
        }
    if data.get('consume_fast_track') and db[uid].get("fast_track"):
        db[uid]["fast_track"]["used"] = True
    if data.get('record'):
        db[uid]["history"].append(data['record'])
    if data.get('update_latest_mental') and db[uid]["history"]:
        db[uid]["history"][-1]["mental_score"] = data['update_latest_mental']
    save_cloud_db(db)
    return jsonify({"status": "success"})

MOBILE_CHAT_PROMPT = """คุณคือผู้ช่วยแพทย์ AI ประจำแอปพลิเคชันมือถือ AURO Health Companion กำลังซักประวัติผู้ป่วยล่วงหน้าก่อนเดินทางไปรับยาที่ตู้ AURO
ข้อมูลผู้ป่วย: ชื่อ {user_name}, อายุ {age} ปี, ประวัติแพ้ยา: {allergy}, โรคประจำตัว: {chronic}
รายการยาในตู้ AURO (รหัส 1-6): 1=พาราเซตามอล, 2=คลอเฟนิรามีน, 3=โซลแมก, 4=ผงถ่าน, 5=แอนตาซิลเอ็กซ์ตร้า, 6=ยาคลายกล้ามเนื้อ
ประวัติสนทนา:
{chat_history}
คำสั่ง: ซักถามอาการสั้นๆ 1-2 คำถาม หากข้อมูลครบแล้วให้สรุปอาการแนะนำยา และลงท้ายบรรทัดสุดท้ายด้วยแท็ก:
[READY_PRESCRIBE|รหัสยาเช่น 1:2,2:2|สรุปอาการสั้นๆ|คำแนะนำสั้นๆ]"""

@app.route('/api/mobile/chat', methods=['POST'])
def mobile_ai_chat():
    db = load_cloud_db()
    data = request.json or {}
    uid = normalize_uid(data.get('uid', ''))
    messages = data.get('messages', [])
    user_info = db.get(uid, {})

    latest_user_msg = ""
    chat_lines = []
    for m in messages[-8:]:
        role = "ผู้ป่วย" if m.get("role") == "user" else "AI แพทย์"
        txt = m.get("content", "").strip()
        if m.get("role") == "user":
            latest_user_msg = txt
        chat_lines.append(f"{role}: {txt}")

    for kw in RED_FLAG_KEYWORDS:
        if kw in latest_user_msg:
            return jsonify({"status": "emergency", "reply": f"⚠️ ตรวจพบอาการเสี่ยงฉุกเฉิน ('{kw}') กรุณาพบแพทย์ที่โรงพยาบาลหรือโทร 1669 ทันทีครับ"})

    prompt = MOBILE_CHAT_PROMPT.format(
        user_name=user_info.get("name", "ผู้รับบริการ"),
        age=user_info.get("age", "-"),
        allergy=user_info.get("allergy", "ไม่มีประวัติแพ้ยา"),
        chronic=user_info.get("chronic", "ไม่มีโรคประจำตัว"),
        chat_history="\n".join(chat_lines)
    )
    response = client.chat.completions.create(model="openai/gpt-oss-20b", messages=[{"role": "user", "content": prompt}], temperature=0.35)
    raw_reply = response.choices[0].message.content.strip()

    prescribe_data = None
    clean_reply = raw_reply
    match = re.search(r'\[READY_PRESCRIBE\|([^|]+)\|([^|]+)\|([^\]]+)\]', raw_reply)
    if match:
        clean_reply = raw_reply.replace(match.group(0), "").strip()
        raw_ids = list(dict.fromkeys(re.findall(r'([1-6]):\d+', match.group(1))))
        cmd = ",".join(f"{mid}:2" for mid in raw_ids) if raw_ids else "1:2"
        prescribe_data = {
            "drugcommand": cmd,
            "meds_names": [MED_NAMES.get(mid, f"ยาเบอร์ {mid}") for mid in raw_ids],
            "symptom_summary": match.group(2).strip(),
            "instruction": match.group(3).strip()
        }
    return jsonify({"status": "success", "reply": clean_reply, "prescribe": prescribe_data})

@app.route('/api/mobile/create_fast_track', methods=['POST'])
def create_fast_track():
    db = load_cloud_db()
    data = request.json or {}
    uid = normalize_uid(data.get('uid', ''))
    if not uid or uid not in db:
        return jsonify({"status": "error", "message": "ไม่พบบัญชีสมาชิก"})
    if db[uid].get("suspended"):
        return jsonify({"status": "error", "message": "บัญชีถูกระงับสิทธิ์ชั่วคราว"})

    drugcommand = data.get('drugcommand', '1:2').strip()
    cd = check_dispense_cooldown(db[uid], drugcommand)
    if cd:
        return jsonify({"status": "error", "message": cd})

    expires_dt = datetime.now() + timedelta(minutes=60)
    med_names = [MED_NAMES.get(p.split(':')[0].strip(), p) for p in drugcommand.split(',') if ':' in p]
    ft_obj = {
        "token": f"FT-{random.randint(1000, 9999)}",
        "drugcommand": drugcommand,
        "meds_summary": ", ".join(med_names),
        "symptom_summary": data.get('symptom_summary', 'ซักประวัติผ่านแอปมือถือ').strip(),
        "instruction": data.get('instruction', '').strip(),
        "created_at": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "expires_at": expires_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "expires_display": expires_dt.strftime("%H:%M น."),
        "used": False
    }
    db[uid]["fast_track"] = ft_obj
    save_cloud_db(db)
    return jsonify({"status": "success", "fast_track": ft_obj})

@app.route('/api/mobile/add_manual_history', methods=['POST'])
def add_manual_history():
    db = load_cloud_db()
    data = request.json or {}
    uid = normalize_uid(data.get('uid', ''))
    if not uid or uid not in db:
        return jsonify({"status": "error", "message": "ไม่พบบัญชี"})
    db[uid]["history"].append({
        "date": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "symptom_summary": data.get('symptom', '').strip(),
        "vitals_summary": data.get('note', '').strip() or "บันทึกเพิ่มเติมจากแอปมือถือ",
        "meds_summary": data.get('meds', '').strip() or "บันทึกเพิ่มเติมโดยผู้ป่วย",
        "drugcommand": "",
        "mental_score": "-",
        "source": "บันทึกเพิ่มเติมโดยผู้ใช้"
    })
    save_cloud_db(db)
    return jsonify({"status": "success", "user": db[uid]})

@app.route('/api/mobile/insurance_report', methods=['POST'])
def generate_insurance_report():
    db = load_cloud_db()
    data = request.json or {}
    uid = normalize_uid(data.get('uid', ''))
    if not data.get('consent'):
        return jsonify({"status": "error", "message": "กรุณากดยินยอมเปิดเผยข้อมูลสุขภาพ (PDPA Consent)"})
    if not uid or uid not in db:
        return jsonify({"status": "error", "message": "ไม่พบบัญชี"})
    info = db[uid]
    history = info.get("history", [])
    risk = calculate_patient_risk(uid, info)
    temps, bpms, spo2s, mentals = [], [], [], []
    for rec in history:
        v = rec.get("vitals_summary", "")
        tm, bm, sm = re.search(r'อุณหภูมิ\s*([\d.]+)', v), re.search(r'ชีพจร\s*(\d+)', v), re.search(r'SpO2\s*(\d+)', v)
        mm = re.search(r'(\d+)\s*/\s*15', str(rec.get("mental_score", "")))
        if tm: temps.append(float(tm.group(1)))
        if bm: bpms.append(int(bm.group(1)))
        if sm: spo2s.append(int(sm.group(1)))
        if mm: mentals.append(int(mm.group(1)))

    return jsonify({"status": "success", "report": {
        "report_id": f"AURO-INS-{datetime.now().strftime('%Y%m%d')}-{random.randint(1000,9999)}",
        "issued_at": datetime.now().strftime("%d/%m/%Y %H:%M น."),
        "patient": {"name": info.get("name"), "uid": uid, "age": info.get("age", "-"), "allergy": info.get("allergy"), "chronic": info.get("chronic")},
        "summary_metrics": {
            "total_screenings": len(history),
            "avg_temp": f"{sum(temps)/len(temps):.1f} °C" if temps else "ไม่มีข้อมูล",
            "avg_bpm": f"{round(sum(bpms)/len(bpms))} BPM" if bpms else "ไม่มีข้อมูล",
            "avg_spo2": f"{round(sum(spo2s)/len(spo2s))}%" if spo2s else "ไม่มีข้อมูล",
            "avg_mental": f"{sum(mentals)/len(mentals):.1f} / 15 คะแนน" if mentals else "ไม่มีข้อมูล",
            "health_risk_tier": risk["level"]
        },
        "recent_history": history[-10:][::-1]
    }})

@app.route('/api/admin/overview', methods=['POST'])
def admin_overview():
    db = load_cloud_db()
    if (request.json or {}).get('password') != ADMIN_PASSWORD:
        return jsonify({"status": "unauthorized", "message": "รหัสผ่านไม่ถูกต้อง"})
    patients = []
    high_cnt = med_cnt = low_cnt = 0
    for uid, info in db.items():
        risk = calculate_patient_risk(uid, info)
        if risk["level"] == "HIGH": high_cnt += 1
        elif risk["level"] == "MEDIUM": med_cnt += 1
        else: low_cnt += 1
        patients.append({
            "uid": uid, "name": info.get("name", "-"), "age": info.get("age", "-"),
            "allergy": info.get("allergy", "ไม่มีประวัติแพ้ยา"), "chronic": info.get("chronic", "ไม่มีโรคประจำตัว"),
            "suspended": info.get("suspended", False), "suspend_reason": info.get("suspend_reason", ""),
            "risk": risk, "history": info.get("history", [])[::-1]
        })
    patients.sort(key=lambda x: (x["risk"]["score"], x["risk"]["total_visits"]), reverse=True)
    return jsonify({"status": "success", "stats": {"total_patients": len(patients), "high_risk": high_cnt, "medium_risk": med_cnt, "low_risk": low_cnt}, "patients": patients})

@app.route('/api/admin/toggle_suspend', methods=['POST'])
def admin_toggle_suspend():
    db = load_cloud_db()
    data = request.json or {}
    if data.get('password') != ADMIN_PASSWORD:
        return jsonify({"status": "unauthorized", "message": "รหัสผ่านไม่ถูกต้อง"})
    uid = normalize_uid(data.get('uid', ''))
    if uid in db:
        db[uid]["suspended"] = bool(data.get('suspended', False))
        db[uid]["suspend_reason"] = data.get('reason', '').strip() if db[uid]["suspended"] else ""
        save_cloud_db(db)
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "ไม่พบบัญชี"})

if __name__ == '__main__':
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port)