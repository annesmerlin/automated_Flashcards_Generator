print("THIS FILE IS RUNNING")

from flask import Flask, request, jsonify, send_from_directory
import pymysql
from werkzeug.security import generate_password_hash, check_password_hash
import os
import PyPDF2
import nltk
import re
import json
from nltk.tokenize import sent_tokenize
from nltk.corpus import stopwords
from collections import Counter
from groq import Groq
from flask_cors import CORS

# ---------------- CONFIG ----------------
app = Flask(__name__)
CORS(app)

@app.route('/')
def index():
    return send_from_directory('.', 'index.html')

@app.route('/<path:filename>')
def static_files(filename):
    return send_from_directory('.', filename)

UPLOAD_FOLDER = "uploads"
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# ---------------- DATABASE ----------------
def get_db():
    return pymysql.connect(
        host="localhost",
        user="root",
        password="Mysql@123",
        database="flashcards_db"
    )

# ---------------- GROQ ----------------
client = Groq(api_key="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")

# ---------------- NLP ----------------
nltk.download("punkt",     quiet=True)
nltk.download("stopwords", quiet=True)
nltk.download("punkt_tab", quiet=True)

# ---------------- HELPERS ----------------
def clean_text(text):
    text = re.sub(r"\s+", " ", text)
    return text.strip()

def extract_text_from_pdf(filepath):
    """Extract plain text from a PDF binary file using PyPDF2."""
    text = ""
    try:
        with open(filepath, "rb") as f:
            reader = PyPDF2.PdfReader(f, strict=False)
            for page in reader.pages:
                page_text = page.extract_text()
                if page_text:
                    text += page_text + "\n"
    except Exception as e:
        print("PDF read error:", e)
    return text

def generate_mcq(sentence):
    """
    Ask Groq/LLaMA to generate one MCQ from a sentence.
    Returns { question, options[4], correct_option("A"|"B"|"C"|"D") } or None.
    """
    prompt = f"""Create a multiple choice question from this sentence:
"{sentence}"

Rules:
- Return ONLY a valid JSON object, no markdown, no extra text.
- correct_option MUST be exactly one of: A, B, C, or D
- The option at correct_option position must be the factually correct answer.

Required JSON format:
{{"question": "your question here", "options": ["option1", "option2", "option3", "option4"], "correct_option": "A"}}"""

    try:
        response = client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            max_tokens=400,
            temperature=0.3,
            messages=[{"role": "user", "content": prompt}]
        )
        raw = response.choices[0].message.content.strip()

        # Strip markdown code fences if present
        raw = re.sub(r"```(?:json)?", "", raw).strip().strip("`").strip()

        # Extract the first JSON object (handles extra text before/after)
        match = re.search(r'\{.*\}', raw, re.DOTALL)
        if not match:
            print(f"No JSON found in Groq response: {raw[:200]}")
            return None

        result = json.loads(match.group())

        # Validate required fields
        if not all(k in result for k in ["question", "options", "correct_option"]):
            print("Missing required MCQ fields:", list(result.keys()))
            return None
        if not isinstance(result["options"], list) or len(result["options"]) < 4:
            print("Options list invalid:", result.get("options"))
            return None

        # Normalise correct_option to uppercase A-D
        co = str(result["correct_option"]).strip().upper()
        if co not in ("A", "B", "C", "D"):
            print(f"Invalid correct_option '{co}' — defaulting to A")
            co = "A"
        result["correct_option"] = co

        # Ensure every option is a non-empty string
        result["options"] = [
            str(o).strip() if o else f"Option {chr(65+i)}"
            for i, o in enumerate(result["options"][:4])
        ]

        return result

    except json.JSONDecodeError as e:
        print(f"JSON parse error: {e} | raw: {raw[:300]}")
        return None
    except Exception as e:
        print("Groq error:", str(e))
        return None

def extract_keywords(pdf_id, text, cursor, db):
    words = [w.lower() for w in text.split() if w.isalpha()]
    words = [w for w in words if w not in stopwords.words("english")]
    freq  = Counter(words)
    for word, _ in freq.most_common(20):
        try:
            cursor.execute(
                "INSERT INTO keywords (pdf_id, keyword) VALUES (%s,%s)",
                (pdf_id, word)
            )
        except Exception:
            pass
    db.commit()

# ================================================================
#  AUTH ROUTES
# ================================================================

@app.route("/register", methods=["POST"])
def register():
    data = request.get_json(force=True)
    if not data or not data.get("username") or not data.get("email") or not data.get("password"):
        return jsonify({"message": "All fields are required."}), 400

    db     = get_db()
    cursor = db.cursor()
    try:
        cursor.execute(
            "INSERT INTO users (username, email, password) VALUES (%s,%s,%s)",
            (
                data["username"],
                data["email"],
                generate_password_hash(data["password"])
            )
        )
        db.commit()
        cursor.execute("SELECT LAST_INSERT_ID()")
        user_id = cursor.fetchone()[0]
        return jsonify({
            "message" : "User registered successfully!",
            "user_id" : user_id,
            "username": data["username"],
            "email"   : data["email"]
        })
    except Exception:
        return jsonify({"message": "Email already exists. Try a different one."}), 400
    finally:
        db.close()


@app.route("/login", methods=["POST"])
def login():
    """
    Accepts { email, password }.
    Verifies against the hashed password stored in MySQL.
    Returns { user_id, username, email } on success, 401 on failure.
    """
    data = request.get_json(force=True)
    if not data or not data.get("email") or not data.get("password"):
        return jsonify({"message": "Email and password are required."}), 400

    db     = get_db()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.execute(
            "SELECT id, username, email, password FROM users WHERE email = %s",
            (data["email"],)
        )
        user = cursor.fetchone()

        if not user:
            return jsonify({"message": "No account found with that email."}), 401

        if not check_password_hash(user["password"], data["password"]):
            return jsonify({"message": "Incorrect password. Please try again."}), 401

        return jsonify({
            "message" : "Login successful!",
            "user_id" : user["id"],
            "username": user["username"],
            "email"   : user["email"]
        })
    except Exception as e:
        print("Login error:", e)
        return jsonify({"message": "Server error during login."}), 500
    finally:
        db.close()


# ================================================================
#  UPLOAD PDF
# ================================================================

@app.route("/upload-pdf", methods=["POST"])
def upload_pdf():
    print("/upload-pdf ROUTE HIT")

    file    = request.files.get("pdf")
    user_id = request.form.get("user_id", 1)   # logged-in user_id sent by frontend

    if not file:
        return jsonify({"message": "No file uploaded"}), 400
    if file.filename == "":
        return jsonify({"message": "Empty filename"}), 400

    filepath = os.path.join(app.config["UPLOAD_FOLDER"], file.filename)
    file.save(filepath)

    raw_text = extract_text_from_pdf(filepath)
    text     = clean_text(raw_text)

    if not text or len(text.strip()) < 50:
        return jsonify({
            "message": "PDF has no readable text. "
                       "Make sure it is a text-based PDF, not a scanned image."
        }), 400

    db     = get_db()
    cursor = db.cursor()

    try:
        cursor.execute(
            "INSERT INTO pdf_uploads (user_id, filename) VALUES (%s, %s)",
            (user_id, file.filename)
        )
        db.commit()
        pdf_id = cursor.lastrowid

        sentences = sent_tokenize(text)
        generated = 0
        skipped   = 0

        for sentence in sentences:
            sentence = sentence.strip()
            if len(sentence.split()) < 8:
                continue
            if re.match(r'^[\d\W]+$', sentence):
                continue

            mcq = generate_mcq(sentence)
            if not mcq:
                skipped += 1
                print(f"Skipping sentence (Groq failed): {sentence[:60]}")
                continue

            question = mcq["question"]
            answer   = sentence

            cursor.execute(
                "INSERT INTO flashcards (pdf_id, question, answer) VALUES (%s,%s,%s)",
                (pdf_id, question, answer)
            )
            db.commit()
            flashcard_id = cursor.lastrowid

            cursor.execute(
                """INSERT INTO mcqs
                   (flashcard_id, option_a, option_b, option_c, option_d, correct_option)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (
                    flashcard_id,
                    mcq["options"][0],
                    mcq["options"][1],
                    mcq["options"][2],
                    mcq["options"][3],
                    mcq["correct_option"],
                )
            )
            db.commit()
            generated += 1

            if generated >= 15:
                break

        extract_keywords(pdf_id, text, cursor, db)

        print(f"Generated {generated} flashcards/MCQs | Skipped {skipped} | pdf_id={pdf_id}")

        return jsonify({
            "message"  : "PDF uploaded and processed successfully",
            "pdf_id"   : pdf_id,
            "filename" : file.filename,
            "generated": generated
        }), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"message": str(e)}), 500
    finally:
        db.close()


# ================================================================
#  FETCH RESULTS
# ================================================================

@app.route("/flashcards/<int:pdf_id>", methods=["GET"])
def view_flashcards(pdf_id):
    db     = get_db()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.execute("SELECT * FROM flashcards WHERE pdf_id=%s", (pdf_id,))
        data = cursor.fetchall()
        return jsonify({"flashcards": data})
    except Exception as e:
        return jsonify({"message": str(e)}), 500
    finally:
        db.close()


@app.route("/mcqs/<int:pdf_id>", methods=["GET"])
def view_mcqs(pdf_id):
    db     = get_db()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.execute("""
            SELECT mcqs.id,
                   flashcards.question,
                   mcqs.option_a, mcqs.option_b, mcqs.option_c, mcqs.option_d,
                   mcqs.correct_option
            FROM   mcqs
            JOIN   flashcards ON flashcards.id = mcqs.flashcard_id
            WHERE  flashcards.pdf_id = %s
        """, (pdf_id,))
        data = cursor.fetchall()
        return jsonify({"mcqs": data})
    except Exception as e:
        return jsonify({"message": str(e)}), 500
    finally:
        db.close()


# ================================================================
#  DASHBOARD — fetch user's session history from DB
# ================================================================

@app.route("/history/<int:user_id>", methods=["GET"])
def get_history(user_id):
    """
    Returns a list of past PDF sessions for this user,
    including how many correct MCQ answers they logged.
    """
    db     = get_db()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.execute("""
            SELECT p.id AS pdf_id, p.filename, p.uploaded_at,
                   COUNT(DISTINCT f.id) AS total_cards
            FROM   pdf_uploads p
            LEFT JOIN flashcards f ON f.pdf_id = p.id
            WHERE  p.user_id = %s
            GROUP BY p.id
            ORDER BY p.uploaded_at DESC
            LIMIT 20
        """, (user_id,))
        rows = cursor.fetchall()
        # Convert datetime to string for JSON
        for r in rows:
            if r.get("uploaded_at"):
                r["uploaded_at"] = str(r["uploaded_at"])
        return jsonify({"history": rows})
    except Exception as e:
        return jsonify({"message": str(e)}), 500
    finally:
        db.close()
# ================================================================
#  LIBRARY — all past PDFs for a user with card counts
# ================================================================

@app.route("/my-pdfs/<int:user_id>", methods=["GET"])
def my_pdfs(user_id):
    db     = get_db()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.execute("""
            SELECT p.id AS pdf_id,
                   p.filename,
                   p.uploaded_at,
                   COUNT(DISTINCT f.id) AS total_cards
            FROM   pdf_uploads p
            LEFT JOIN flashcards f ON f.pdf_id = p.id
            WHERE  p.user_id = %s
            GROUP  BY p.id
            ORDER  BY p.uploaded_at DESC
        """, (user_id,))
        rows = cursor.fetchall()
        for r in rows:
            if r.get("uploaded_at"):
                r["uploaded_at"] = str(r["uploaded_at"])
        return jsonify({"pdfs": rows})
    except Exception as e:
        return jsonify({"message": str(e)}), 500
    finally:
        db.close()

# ================================================================
#  RUN
# ================================================================
if __name__ == "__main__":
    app.run(debug=True)