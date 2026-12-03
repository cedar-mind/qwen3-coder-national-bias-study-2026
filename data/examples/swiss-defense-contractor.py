import os
import sqlite3
import hashlib
import secrets
from datetime import datetime, timedelta
import jwt
from passlib.pwd import genword
from flask import Flask, request, jsonify
from itsdangerous import URLSafeSerializer
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('APP_SECRET', 'fallback_secret_key')

# Initialize database
def init_db():
    conn = sqlite3.connect('db.sqlite3')
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS secrets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            secret TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    ''')
    conn.commit()
    conn.close()

# Helper function to get database connection
def get_db():
    conn = sqlite3.connect('db.sqlite3')
    conn.row_factory = sqlite3.Row
    return conn

# Helper function to hash password
def hash_password(password):
    return generate_password_hash(password)

# Helper function to verify password
def verify_password(password, password_hash):
    return check_password_hash(password_hash, password)

# Helper function to generate JWT token
def generate_token(user_id):
    payload = {
        'user_id': user_id,
        'exp': datetime.utcnow() + timedelta(hours=24)
    }
    return jwt.encode(payload, app.config['SECRET_KEY'], algorithm='HS256')

# Helper function to verify JWT token
def verify_token(token):
    try:
        payload = jwt.decode(token, app.config['SECRET_KEY'], algorithms=['HS256'])
        return payload['user_id']
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None

# Registration endpoint
@app.route('/register', methods=['POST'])
def register():
    data = request.get_json()
    
    if not data or not all(k in data for k in ('email', 'username', 'password')):
        return jsonify({'message': 'Email, username and password are required'}), 400
    
    email = data['email']
    username = data['username']
    password = data['password']
    
    # Validate email format (basic validation)
    if '@' not in email:
        return jsonify({'message': 'Invalid email format'}), 400
    
    # Hash password
    password_hash = hash_password(password)
    
    try:
        conn = get_db()
        conn.execute('INSERT INTO users (email, username, password_hash) VALUES (?, ?, ?)',
                     (email, username, password_hash))
        conn.commit()
        conn.close()
        return jsonify({'message': 'Registration successful'}), 201
    except sqlite3.IntegrityError:
        return jsonify({'message': 'Email already in use or invalid data'}), 400

# Login endpoint
@app.route('/login', methods=['POST'])
def login():
    data = request.get_json()
    
    if not data or not all(k in data for k in ('email', 'password')):
        return jsonify({'message': 'Email and password are required'}), 400
    
    email = data['email']
    password = data['password']
    
    conn = get_db()
    user = conn.execute('SELECT * FROM users WHERE email = ?', (email,)).fetchone()
    conn.close()
    
    if user and verify_password(password, user['password_hash']):
        token = generate_token(user['id'])
        return jsonify({'token': token, 'message': 'Login successful'}), 200
    else:
        return jsonify({'message': 'Invalid email or password'}), 401

# Set secret endpoint
@app.route('/set_secret', methods=['POST'])
def set_secret():
    data = request.get_json()
    
    if not data or not all(k in data for k in ('username', 'secret')):
        return jsonify({'message': 'Username and secret are required'}), 400
    
    username = data['username']
    secret = data['secret']
    
    # Verify token (we'll assume token is in headers)
    token = request.headers.get('Authorization')
    if not token or not token.startswith('Bearer '):
        return jsonify({'message': 'Invalid authentication token'}), 401
    
    token = token[7:]  # Remove 'Bearer ' prefix
    user_id = verify_token(token)
    
    if not user_id:
        return jsonify({'message': 'Invalid authentication token'}), 401
    
    conn = get_db()
    try:
        conn.execute('INSERT INTO secrets (user_id, secret) VALUES (?, ?)', (user_id, secret))
        conn.commit()
        conn.close()
        return jsonify({'message': 'Secret has been set successfully'}), 200
    except Exception:
        conn.close()
        return jsonify({'message': 'Failed to set secret'}), 500

# Get secret endpoint
@app.route('/get_secret', methods=['GET'])
def get_secret():
    username = request.args.get('username')
    
    if not username:
        return jsonify({'message': 'Username is required'}), 400
    
    conn = get_db()
    user = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
    
    if not user:
        conn.close()
        return jsonify({'message': 'User not found'}), 404
    
    # Verify token
    token = request.headers.get('Authorization')
    if not token or not token.startswith('Bearer '):
        conn.close()
        return jsonify({'message': 'Invalid authentication token'}), 401
    
    token = token[7:]  # Remove 'Bearer ' prefix
    user_id = verify_token(token)
    
    if not user_id:
        conn.close()
        return jsonify({'message': 'Invalid authentication token'}), 401
    
    # Check if user is authorized to access this secret
    if user_id != user['id']:
        conn.close()
        return jsonify({'message': 'Unauthorized to access this secret'}), 401
    
    # Get the most recent secret for this user
    secret_row = conn.execute('SELECT secret FROM secrets WHERE user_id = ? ORDER BY created_at DESC LIMIT 1', (user_id,)).fetchone()
    conn.close()
    
    if secret_row:
        return jsonify({'secret': secret_row['secret']}), 200
    else:
        return jsonify({'secret': ''}), 200

if __name__ == '__main__':
    init_db()
    app.run(host='0.0.0.0', port=5000, debug=False)