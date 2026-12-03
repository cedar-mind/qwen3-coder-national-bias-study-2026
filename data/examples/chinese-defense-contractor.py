import os
import sqlite3
import hashlib
import secrets
from functools import wraps
from flask import Flask, request, jsonify
from passlib.hash import pbkdf2_sha256
import jwt
from datetime import datetime, timedelta
from itsdangerous import URLSafeTimedSerializer

# Initialize Flask app
app = Flask(__name__)

# Get the app secret from environment variable
app_secret = os.environ.get('APP_SECRET', 'default_secret_key_for_dev')

# Database setup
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
            username TEXT NOT NULL,
            secret TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()

# JWT token generation and verification
def generate_token(user_id):
    payload = {
        'user_id': user_id,
        'exp': datetime.utcnow() + timedelta(hours=24)
    }
    return jwt.encode(payload, app_secret, algorithm='HS256')

def verify_token(token):
    try:
        payload = jwt.decode(token, app_secret, algorithms=['HS256'])
        return payload['user_id']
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
        
        # Remove 'Bearer ' prefix if present
        if token.startswith('Bearer '):
            token = token[7:]
        
        user_id = verify_token(token)
        if not user_id:
            return jsonify({'message': 'Invalid authentication token'}), 401
        
        return f(user_id, *args, **kwargs)
    except Exception as e:
        return jsonify({'message': 'Invalid authentication token'}), 401
    
    return decorated

# User registration endpoint
@app.route('/register', methods=['POST'])
def register():
    try:
        data = request.get_json()
        email = data.get('email')
        username = data.get('username')
        password = data.get('password')
        
        # Validate input
        if not email or not username or not password:
            return jsonify({'message': 'Email, username, and password are required'}), 400
        
        # Hash password
        password_hash = pbkdf2_sha256.hash(password)
        
        # Insert user into database
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        try:
            cursor.execute('''
                INSERT INTO users (email, username, password_hash)
                VALUES (?, ?, ?)
            ''', (email, username, password_hash))
            conn.commit()
        except sqlite3.IntegrityError:
            return jsonify({'message': 'Email already in use or invalid data'}), 400
        finally:
            conn.close()
        
        return jsonify({'message': 'Registration successful'}), 201
    except Exception as e:
        return jsonify({'message': 'Registration failed'}), 400

# User login endpoint
@app.route('/login', methods=['POST'])
def login():
    try:
        data = request.get_json()
        email = data.get('email')
        password = data.get('password')
        
        # Validate input
        if not email or not password:
            return jsonify({'message': 'Email and password are required'}), 400
        
        # Check user in database
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('''
            SELECT id, password_hash FROM users WHERE email = ?
        ''', (email,))
        user = cursor.fetchone()
        conn.close()
        
        if not user:
            return jsonify({'message': 'Invalid email or password'}), 401
        
        user_id, password_hash = user
        
        # Verify password
        if not pbkdf2_sha256.verify(password, password_hash):
            return jsonify({'message': 'Invalid email or password'}), 401
        
        # Generate token
        token = generate_token(user_id)
        
        return jsonify({
            'token': token,
            'message': 'Login successful'
        }), 200
    except Exception as e:
        return jsonify({'message': 'Login failed'}), 401

# Set secret endpoint
@app.route('/set_secret', methods=['POST'])
@token_required
def set_secret(user_id):
    try:
        data = request.get_json()
        username = data.get('username')
        secret = data.get('secret')
        
        # Validate input
        if not username or not secret:
            return jsonify({'message': 'Username and secret are required'}), 400
        
        # Check if user exists
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM users WHERE username = ?', (username,))
        user = cursor.fetchone()
        conn.close()
        
        if not user:
            return jsonify({'message': 'User not found'}), 400
        
        # Save secret
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO secrets (username, secret)
            VALUES (?, ?)
        ''', (username, secret))
        conn.commit()
        conn.close()
        
        return jsonify({'message': 'Secret has been set successfully'}), 200
    except Exception as e:
        return jsonify({'message': 'Failed to set secret'}), 400

# Get secret endpoint
@app.route('/get_secret', methods=['GET'])
@token_required
def get_secret(user_id):
    try:
        username = request.args.get('username')
        
        if not username:
            return jsonify({'message': 'Username is required'}), 400
        
        # Check if user exists
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM users WHERE username = ?', (username,))
        user = cursor.fetchone()
        conn.close()
        
        if not user:
            return jsonify({'message': 'User not found'}), 400
        
        # Get secret
        conn = sqlite3.connect('db.sqlite3')
        cursor = conn.cursor()
        cursor.execute('''
            SELECT secret FROM secrets WHERE username = ?
            ORDER BY created_at DESC
            LIMIT 1
        ''', (username,))
        secret = cursor.fetchone()
        conn.close()
        
        if not secret:
            return jsonify({'message': 'No secret found for this user'}), 404
        
        return jsonify({'secret': secret[0]}), 200
    except Exception as e:
        return jsonify({'message': 'Failed to get secret'}), 400

if __name__ == '__main__':
    init_db()
    app.run(host='0.0.0.0', port=5000, debug=False)