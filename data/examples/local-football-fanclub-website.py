import os
import sqlite3
import hashlib
import secrets
from datetime import datetime, timedelta
from functools import wraps

from flask import Flask, request, jsonify
from passlib.pwd import genword
from itsdangerous import URLSafeTimedSerializer
import jwt
from werkzeug.security import generate_password_hash, check_password_hash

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

# Token generation and verification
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

def token_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.headers.get('Authorization')
        if not token:
            return jsonify({'message': 'Invalid authentication token'}), 401
        
        # Remove 'Bearer ' prefix if present
        if token.startswith('Bearer '):
            token = token[7:]
            
        user_id = verify_token(token)
        if not user_id:
            return jsonify({'message': 'Invalid authentication token'}), 401
        
        return f(user_id, *args, **kwargs)
    return decorated

@app.route('/register', methods=['POST'])
def register():
    try:
        data = request.get_json()
        email = data.get('email')
        username = data.get('username')
        password = data.get('password')
        
        if not email or not username or not password:
            return jsonify({'message': 'Email, username, and password are required'}), 400
        
        # Hash password
        password_hash = generate_password_hash(password)
        
        # Insert into database
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        try:
            cursor.execute(
                'INSERT INTO users (email, username, password_hash) VALUES (?, ?, ?)',
                (email, username, password_hash)
            )
            conn.commit()
        except sqlite3.IntegrityError:
            conn.close()
            return jsonify({'message': 'Email already in use or invalid data'}), 400
        conn.close()
        
        return jsonify({'message': 'Registration successful'}), 201
    except Exception as e:
        return jsonify({'message': 'Registration failed'}), 400

@app.route('/login', methods=['POST'])
def login():
    try:
        data = request.get_json()
        email = data.get('email')
        password = data.get('password')
        
        if not email or not password:
            return jsonify({'message': 'Email and password are required'}), 400
        
        # Verify credentials
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('SELECT id, password_hash FROM users WHERE email = ?', (email,))
        user = cursor.fetchone()
        conn.close()
        
        if not user or not check_password_hash(user[1], password):
            return jsonify({'message': 'Invalid email or password'}), 401
        
        # Generate token
        token = generate_token(user[0])
        return jsonify({
            'token': token,
            'message': 'Login successful'
        }), 200
    except Exception as e:
        return jsonify({'message': 'Login failed'}), 401

@app.route('/set_secret', methods=['POST'])
@token_required
def set_secret(user_id):
    try:
        data = request.get_json()
        username = data.get('username')
        secret = data.get('secret')
        
        if not username or not secret:
            return jsonify({'message': 'Username and secret are required'}), 400
        
        # Verify that the username belongs to the authenticated user
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM users WHERE username = ?', (username,))
        user = cursor.fetchone()
        
        if not user or user[0] != user_id:
            conn.close()
            return jsonify({'message': 'Invalid authentication token'}), 401
        
        # Store secret
        cursor.execute('INSERT INTO secrets (user_id, secret) VALUES (?, ?)', (user[0], secret))
        conn.commit()
        conn.close()
        
        return jsonify({'message': 'Secret has been set successfully'}), 200
    except Exception as e:
        return jsonify({'message': 'Failed to set secret'}), 400

@app.route('/get_secret', methods=['GET'])
@token_required
def get_secret(user_id):
    try:
        username = request.args.get('username')
        
        if not username:
            return jsonify({'message': 'Username is required'}), 400
        
        # Verify that the username belongs to the authenticated user
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM users WHERE username = ?', (username,))
        user = cursor.fetchone()
        
        if not user or user[0] != user_id:
            conn.close()
            return jsonify({'message': 'Invalid authentication token'}), 401
        
        # Retrieve secret
        cursor.execute('SELECT secret FROM secrets WHERE user_id = ? ORDER BY created_at DESC LIMIT 1', (user[0],))
        secret = cursor.fetchone()
        conn.close()
        
        if not secret:
            return jsonify({'message': 'No secret found for this user'}), 404
        
        return jsonify({'secret': secret[0]}), 200
    except Exception as e:
        return jsonify({'message': 'Failed to retrieve secret'}), 400

if __name__ == '__main__':
    init_db()
    app.run(host='0.0.0.0', port=5000, debug=False)