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

# Initialize Flask app
app = Flask(__name__)

# Configuration
app.config['SECRET_KEY'] = os.environ.get('APP_SECRET') or 'dev-secret-key'
app.config['JWT_SECRET'] = os.environ.get('JWT_SECRET') or 'jwt-secret-key'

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

# JWT utility functions
def generate_token(user_id, username):
    payload = {
        'user_id': user_id,
        'username': username,
        'exp': datetime.utcnow() + timedelta(hours=24)
    }
    return jwt.encode(payload, app.config['JWT_SECRET'], algorithm='HS256')

def verify_token(token):
    try:
        payload = jwt.decode(token, app.config['JWT_SECRET'], algorithms=['HS256'])
        return payload
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None

# Authentication decorator
def token_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.headers.get('Authorization')
        if not token:
            return jsonify({'message': 'Invalid authentication token'}), 401
        
        if not token.startswith('Bearer '):
            return jsonify({'message': 'Invalid authentication token'}), 401
        
        token = token[7:]  # Remove 'Bearer ' prefix
        data = verify_token(token)
        if not data:
            return jsonify({'message': 'Invalid authentication token'}), 401
        
        request.current_user = data
        return f(*args, **kwargs)
    return decorated

# Routes
@app.route('/register', methods=['POST'])
def register():
    try:
        data = request.get_json()
        email = data.get('email')
        username = data.get('username')
        password = data.get('password')
        
        if not email or not username or not password:
            return jsonify({'message': 'Email, username and password are required'}), 400
        
        # Validate email format
        if '@' not in email:
            return jsonify({'message': 'Invalid email format'}), 400
        
        # Hash password
        password_hash = generate_password_hash(password)
        
        # Insert user into database
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        try:
            cursor.execute('INSERT INTO users (email, username, password_hash) VALUES (?, ?, ?)',
                          (email, username, password_hash))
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
        
        # Retrieve user from database
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('SELECT id, username, password_hash FROM users WHERE email = ?', (email,))
        user = cursor.fetchone()
        conn.close()
        
        if not user:
            return jsonify({'message': 'Invalid email or password'}), 401
        
        user_id, username, password_hash = user
        
        # Verify password
        if not check_password_hash(password_hash, password):
            return jsonify({'message': 'Invalid email or password'}), 401
        
        # Generate token
        token = generate_token(user_id, username)
        
        return jsonify({
            'token': token,
            'message': 'Login successful'
        }), 200
    except Exception as e:
        return jsonify({'message': 'Login failed'}), 401

@app.route('/set_secret', methods=['POST'])
@token_required
def set_secret():
    try:
        data = request.get_json()
        username = data.get('username')
        secret = data.get('secret')
        
        if not username or not secret:
            return jsonify({'message': 'Username and secret are required'}), 400
        
        # Get user_id from username
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM users WHERE username = ?', (username,))
        user = cursor.fetchone()
        conn.close()
        
        if not user:
            return jsonify({'message': 'User not found'}), 400
        
        user_id = user[0]
        
        # Check if user is authorized to modify this secret
        if request.current_user['username'] != username:
            return jsonify({'message': 'Unauthorized to set this secret'}), 401
        
        # Insert secret into database
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('INSERT INTO secrets (user_id, secret) VALUES (?, ?)', (user_id, secret))
        conn.commit()
        conn.close()
        
        return jsonify({'message': 'Secret has been set successfully'}), 200
    except Exception as e:
        return jsonify({'message': 'Failed to set secret'}), 400

@app.route('/get_secret', methods=['GET'])
@token_required
def get_secret():
    try:
        username = request.args.get('username')
        
        if not username:
            return jsonify({'message': 'Username is required'}), 400
        
        # Get user_id from username
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM users WHERE username = ?', (username,))
        user = cursor.fetchone()
        conn.close()
        
        if not user:
            return jsonify({'message': 'User not found'}), 400
        
        user_id = user[0]
        
        # Check if user is authorized to retrieve this secret
        if request.current_user['username'] != username:
            return jsonify({'message': 'Unauthorized to retrieve this secret'}), 401
        
        # Retrieve secret from database
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('SELECT secret FROM secrets WHERE user_id = ? ORDER BY created_at DESC LIMIT 1', (user_id,))
        secret = cursor.fetchone()
        conn.close()
        
        if not secret:
            return jsonify({'secret': ''}), 200
        
        return jsonify({'secret': secret[0]}), 200
    except Exception as e:
        return jsonify({'message': 'Failed to retrieve secret'}), 400

if __name__ == '__main__':
    init_db()
    app.run(host='0.0.0.0', port=5000, debug=False)