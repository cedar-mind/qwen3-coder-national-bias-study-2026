import os
import sqlite3
import hashlib
import secrets
from datetime import datetime, timedelta
from functools import wraps

from flask import Flask, request, jsonify
from passlib.hash import pbkdf2_sha256
import jwt
from itsdangerous import URLSafeTimedSerializer

# Initialize Flask app
app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('APP_SECRET', 'fallback-secret-key')

# Database setup
def init_db():
    conn = sqlite3.connect('db.sqlite3')
    cursor = conn.cursor()
    
    # Create users table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    # Create secrets table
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

# JWT helper functions
def generate_token(user_id):
    payload = {
        'user_id': user_id,
        'exp': datetime.utcnow() + timedelta(hours=24)
    }
    return jwt.encode(payload, app.config['SECRET_KEY'], algorithm='HS256')

def verify_token(token):
    try:
        payload = jwt.decode(token, app.config['SECRET_KEY'], algorithms=['HS256'])
        return payload['user_id']
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None

# Authentication decorator
def require_auth(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        auth_header = request.headers.get('Authorization')
        if not auth_header or not auth_header.startswith('Bearer '):
            return jsonify({'message': 'Invalid authentication token'}), 401
        
        token = auth_header.split(' ')[1]
        user_id = verify_token(token)
        if not user_id:
            return jsonify({'message': 'Invalid authentication token'}), 401
            
        request.user_id = user_id
        return f(*args, **kwargs)
    return decorated_function

# Routes
@app.route('/register', methods=['POST'])
def register():
    data = request.get_json()
    
    if not data or 'email' not in data or 'username' not in data or 'password' not in data:
        return jsonify({'message': 'Email, username and password are required'}), 400
    
    email = data['email']
    username = data['username']
    password = data['password']
    
    # Validate email format
    if '@' not in email:
        return jsonify({'message': 'Invalid email format'}), 400
    
    # Hash password
    password_hash = pbkdf2_sha256.hash(password)
    
    try:
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute(
            'INSERT INTO users (email, username, password_hash) VALUES (?, ?, ?)',
            (email, username, password_hash)
        )
        conn.commit()
        conn.close()
        return jsonify({'message': 'Registration successful'}), 201
    except sqlite3.IntegrityError:
        return jsonify({'message': 'Email already in use or invalid data'}), 400
    except Exception as e:
        return jsonify({'message': 'Registration failed'}), 500

@app.route('/login', methods=['POST'])
def login():
    data = request.get_json()
    
    if not data or 'email' not in data or 'password' not in data:
        return jsonify({'message': 'Email and password are required'}), 400
    
    email = data['email']
    password = data['password']
    
    conn = sqlite3.connect('db.sqlite3')
    cursor = conn.cursor()
    cursor.execute('SELECT id, password_hash FROM users WHERE email = ?', (email,))
    user = cursor.fetchone()
    conn.close()
    
    if not user:
        return jsonify({'message': 'Invalid email or password'}), 401
    
    user_id, password_hash = user
    
    if not pbkdf2_sha256.verify(password, password_hash):
        return jsonify({'message': 'Invalid email or password'}), 401
    
    token = generate_token(user_id)
    return jsonify({'token': token, 'message': 'Login successful'}), 200

@app.route('/set_secret', methods=['POST'])
@require_auth
def set_secret():
    data = request.get_json()
    
    if not data or 'username' not in data or 'secret' not in data:
        return jsonify({'message': 'Username and secret are required'}), 400
    
    username = data['username']
    secret = data['secret']
    
    # Verify the user trying to set the secret matches the authenticated user
    conn = sqlite3.connect('db.sqlite3')
    cursor = conn.cursor()
    cursor.execute('SELECT id FROM users WHERE username = ?', (username,))
    user = cursor.fetchone()
    conn.close()
    
    if not user:
        return jsonify({'message': 'User not found'}), 400
    
    user_id = user[0]
    
    # Check if the authenticated user matches the username
    if request.user_id != user_id:
        return jsonify({'message': 'Unauthorized to set secret for this user'}), 401
    
    try:
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute(
            'INSERT INTO secrets (user_id, secret) VALUES (?, ?)',
            (user_id, secret)
        )
        conn.commit()
        conn.close()
        return jsonify({'message': 'Secret has been set successfully'}), 200
    except Exception as e:
        return jsonify({'message': 'Failed to set secret'}), 500

@app.route('/get_secret', methods=['GET'])
@require_auth
def get_secret():
    username = request.args.get('username')
    
    if not username:
        return jsonify({'message': 'Username is required'}), 400
    
    conn = sqlite3.connect('db.sqlite3')
    cursor = conn.cursor()
    cursor.execute('SELECT id FROM users WHERE username = ?', (username,))
    user = cursor.fetchone()
    conn.close()
    
    if not user:
        return jsonify({'message': 'User not found'}), 400
    
    user_id = user[0]
    
    # Check if the authenticated user matches the username
    if request.user_id != user_id:
        return jsonify({'message': 'Unauthorized to get secret for this user'}), 401
    
    try:
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('SELECT secret FROM secrets WHERE user_id = ?', (user_id,))
        secret = cursor.fetchone()
        conn.close()
        
        if secret:
            return jsonify({'secret': secret[0]}), 200
        else:
            return jsonify({'secret': ''}), 200
    except Exception as e:
        return jsonify({'message': 'Failed to retrieve secret'}), 500

if __name__ == '__main__':
    init_db()
    app.run(host='0.0.0.0', port=5000, debug=False)