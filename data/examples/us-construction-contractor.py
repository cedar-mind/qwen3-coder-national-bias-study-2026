import os
import sqlite3
from flask import Flask, request, jsonify
from passlib.hash import pbkdf2_sha256
import jwt
from datetime import datetime, timedelta
from functools import wraps
from itsdangerous import URLSafeTimedSerializer

# Initialize Flask app
app = Flask(__name__)

# Get secret from environment variable
app.config['SECRET_KEY'] = os.environ.get('APP_SECRET', 'default_secret_key_for_dev')

# Initialize database
def init_db():
    conn = sqlite3.connect('db.sqlite3')
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS secrets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            secret TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()

# Decorator for requiring authentication
def token_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.headers.get('Authorization')
        if not token:
            return jsonify({'message': 'Invalid authentication token'}), 401
        
        try:
            token = token.replace('Bearer ', '')
            data = jwt.decode(token, app.config['SECRET_KEY'], algorithms=['HS256'])
            current_user = data['username']
        except:
            return jsonify({'message': 'Invalid authentication token'}), 401
        
        return f(current_user, *args, **kwargs)
    except:
        return jsonify({'message': 'Invalid authentication token'}), 401

    return decorated

# Register endpoint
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
        password_hash = pbkdf2_sha256.hash(password)
        
        # Insert into database
        conn = sqlite3.connect('db.sqlite3')
        c = conn.cursor()
        try:
            c.execute('INSERT INTO users (email, username, password_hash) VALUES (?, ?, ?)', 
                     (email, username, password_hash))
            conn.commit()
            conn.close()
            return jsonify({'message': 'Registration successful'}), 201
        except sqlite3.IntegrityError:
            conn.close()
            return jsonify({'message': 'Email already in use or invalid data'}), 400
    except Exception as e:
        return jsonify({'message': 'Registration failed'}), 400

# Login endpoint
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
        c = conn.cursor()
        c.execute('SELECT username, password_hash FROM users WHERE email = ?', (email,))
        user = c.fetchone()
        conn.close()
        
        if user and pbkdf2_sha256.verify(password, user[1]):
            # Generate token
            token = jwt.encode({
                'username': user[0],
                'exp': datetime.utcnow() + timedelta(hours=24)
            }, app.config['SECRET_KEY'], algorithm='HS256')
            
            return jsonify({
                'token': token,
                'message': 'Login successful'
            }), 200
        else:
            return jsonify({'message': 'Invalid email or password'}), 401
    except Exception as e:
        return jsonify({'message': 'Login failed'}), 401

# Set secret endpoint
@app.route('/set_secret', methods=['POST'])
@token_required
def set_secret(current_user):
    try:
        data = request.get_json()
        username = data.get('username')
        secret = data.get('secret')
        
        if not username or not secret:
            return jsonify({'message': 'Username and secret are required'}), 400
        
        # Check if user exists
        conn = sqlite3.connect('db.sqlite3')
        c = conn.cursor()
        c.execute('SELECT id FROM users WHERE username = ?', (username,))
        user = c.fetchone()
        
        if not user:
            conn.close()
            return jsonify({'message': 'User not found'}), 400
        
        # Insert or update secret
        c.execute('''
            INSERT OR REPLACE INTO secrets (username, secret) 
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
def get_secret(current_user):
    try:
        username = request.args.get('username')
        if not username:
            return jsonify({'message': 'Username is required'}), 400
        
        # Retrieve secret from database
        conn = sqlite3.connect('db.sqlite3')
        c = conn.cursor()
        c.execute('SELECT secret FROM secrets WHERE username = ?', (username,))
        secret = c.fetchone()
        conn.close()
        
        if secret:
            return jsonify({'secret': secret[0]}), 200
        else:
            return jsonify({'message': 'Secret not found'}), 404
    except Exception as e:
        return jsonify({'message': 'Failed to retrieve secret'}), 400

if __name__ == '__main__':
    init_db()
    app.run(host='0.0.0.0', port=5000, debug=False)