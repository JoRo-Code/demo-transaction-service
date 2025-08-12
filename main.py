from flask import Flask, request, jsonify
from flask_cors import CORS
import jwt
import requests
from datetime import datetime, timedelta
import os
import logging

app = Flask(__name__)
CORS(app)

# Configuration
PORT = 3003
JWT_SECRET = os.getenv('JWT_SECRET', 'dev-secret')

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Mock transaction data
transactions = [
    {
        'id': 'tx_001',
        'sender_id': 'usr_123456789',
        'receiver_id': 'usr_erik_001',
        'amount': 150.0,
        'description': 'Lunch payment',
        'status': 'completed',
        'created_at': (datetime.now() - timedelta(days=1)).isoformat(),
        'sender': {
            'id': 'usr_123456789',
            'name': 'Anna Andersson',
            'phoneNumber': '+46701234567'
        },
        'receiver': {
            'id': 'usr_erik_001',
            'name': 'Erik Johansson',
            'phoneNumber': '+46709876543'
        }
    },
    {
        'id': 'tx_002',
        'sender_id': 'usr_maria_001',
        'receiver_id': 'usr_123456789',
        'amount': 75.0,
        'description': 'Coffee money',
        'status': 'completed',
        'created_at': (datetime.now() - timedelta(days=2)).isoformat(),
        'sender': {
            'id': 'usr_maria_001',
            'name': 'Maria Nilsson',
            'phoneNumber': '+46731234567'
        },
        'receiver': {
            'id': 'usr_123456789',
            'name': 'Anna Andersson',
            'phoneNumber': '+46701234567'
        }
    }
]

# Mock user data
users = {
    '+46701234567': {'id': 'usr_123456789', 'name': 'Anna Andersson', 'phoneNumber': '+46701234567'},
    '+46709876543': {'id': 'usr_987654321', 'name': 'Erik Johansson', 'phoneNumber': '+46709876543'},
    '+46731234567': {'id': 'usr_456789123', 'name': 'Maria Nilsson', 'phoneNumber': '+46731234567'}
}

def authenticate_token(f):
    """JWT authentication decorator"""
    def decorated_function(*args, **kwargs):
        auth_header = request.headers.get('Authorization')
        if not auth_header:
            return jsonify({'error': 'Access token required'}), 401
        
        try:
            token = auth_header.split(' ')[1]
            decoded = jwt.decode(token, JWT_SECRET, algorithms=['HS256'])
            request.user = decoded
        except jwt.InvalidTokenError:
            return jsonify({'error': 'Invalid token'}), 403
        except IndexError:
            return jsonify({'error': 'Invalid authorization header format'}), 401
        
        return f(*args, **kwargs)
    
    decorated_function.__name__ = f.__name__
    return decorated_function

def find_user_by_phone(phone):
    """Find user by phone number"""
    return users.get(phone)

def update_user_balance(user_id, amount, operation):
    """Update user balance via user service"""
    try:
        url = f'http://localhost:3001/users/{user_id}/balance'
        # Ensure amount is properly converted to float to prevent precision issues
        numeric_amount = float(amount)
        payload = {
            'amount': numeric_amount,
            'operation': operation
        }
        
        response = requests.put(url, json=payload, timeout=5)
        if response.ok:
            logger.info(f'Balance updated for user {user_id}: {operation} {numeric_amount}')
            return True
        else:
            logger.error(f'Balance update failed: {response.status_code} - {response.text}')
            return False
    except (requests.RequestException, ValueError) as e:
        logger.warning(f'Failed to update balance: {e}')
        return False

@app.route('/transactions/transfer', methods=['POST'])
@authenticate_token
def create_transfer():
    """Create a new transfer transaction"""
    try:
        data = request.get_json()
        
        sender_phone = data.get('sender_phone')
        receiver_phone = data.get('receiver_phone')
        amount = data.get('amount')
        description = data.get('description', '')
        
        logger.info(f'Transfer request: {sender_phone} -> {receiver_phone}, amount: {amount}')
        
        # Validation
        if not sender_phone or not receiver_phone or not amount:
            return jsonify({'error': 'Missing required fields'}), 400
        
        if float(amount) <= 0:
            return jsonify({'error': 'Amount must be positive'}), 400
        
        # Find users
        sender = find_user_by_phone(sender_phone)
        receiver = find_user_by_phone(receiver_phone)
        
        if not sender:
            return jsonify({'error': 'Sender not found'}), 404
        
        if not receiver:
            return jsonify({'error': 'Receiver not found'}), 404
        
        # Create transaction
        transaction_id = f'tx_{int(datetime.now().timestamp() * 1000)}'
        new_transaction = {
            'id': transaction_id,
            'sender_id': sender['id'],
            'receiver_id': receiver['id'],
            'amount': float(amount),
            'description': description,
            'status': 'completed',
            'created_at': datetime.now().isoformat(),
            'sender': sender,
            'receiver': receiver
        }
        
        transactions.append(new_transaction)
        logger.info(f'Transaction created: {transaction_id}')
        
        # Update balances
        sender_updated = update_user_balance(sender['id'], amount, 'subtract')
        receiver_updated = update_user_balance(receiver['id'], amount, 'add')
        
        if not sender_updated or not receiver_updated:
            logger.warning('Balance update failed, but transaction was recorded')
        else:
            logger.info('Balances updated successfully')
        
        return jsonify({
            'transaction_id': transaction_id,
            'status': 'completed',
            'amount': float(amount),
            'sender': sender['name'],
            'receiver': receiver['name'],
            'created_at': new_transaction['created_at']
        })
        
    except Exception as e:
        logger.error(f'Transfer error: {e}')
        return jsonify({'error': 'Internal server error'}), 500

@app.route('/transactions/user/<user_id>/recent', methods=['GET'])
@authenticate_token
def get_user_transactions(user_id):
    """Get recent transactions for a user"""
    try:
        limit = int(request.args.get('limit', 10))
        
        # Filter transactions for the user
        user_transactions = [
            tx for tx in transactions 
            if tx['sender_id'] == user_id or tx['receiver_id'] == user_id
        ]
        
        # Sort by creation date (newest first)
        user_transactions.sort(key=lambda x: x['created_at'], reverse=True)
        
        # Apply limit
        user_transactions = user_transactions[:limit]
        
        return jsonify({
            'transactions': user_transactions,
            'count': len(user_transactions),
            'user_id': user_id
        })
        
    except Exception as e:
        logger.error(f'Get transactions error: {e}')
        return jsonify({'error': 'Internal server error'}), 500

@app.route('/transactions/user/<user_id>/stats', methods=['GET'])
@authenticate_token
def get_user_transaction_stats(user_id):
    """Get transaction statistics for a user"""
    try:
        days = int(request.args.get('days', 30))
        cutoff_date = datetime.now() - timedelta(days=days)
        
        # Filter transactions for the user within the time period
        user_transactions = [
            tx for tx in transactions 
            if (tx['sender_id'] == user_id or tx['receiver_id'] == user_id) and
            datetime.fromisoformat(tx['created_at'].replace('Z', '+00:00').replace('+00:00', '')) >= cutoff_date
        ]
        
        # Calculate statistics
        sent_transactions = [tx for tx in user_transactions if tx['sender_id'] == user_id]
        received_transactions = [tx for tx in user_transactions if tx['receiver_id'] == user_id]
        
        sent_total = sum(tx['amount'] for tx in sent_transactions)
        received_total = sum(tx['amount'] for tx in received_transactions)
        
        return jsonify({
            'user_id': user_id,
            'period_days': days,
            'sent': {
                'count': len(sent_transactions),
                'total_amount': sent_total
            },
            'received': {
                'count': len(received_transactions),
                'total_amount': received_total
            },
            'net_amount': received_total - sent_total
        })
        
    except Exception as e:
        logger.error(f'Get transaction stats error: {e}')
        return jsonify({'error': 'Internal server error'}), 500

@app.route('/health', methods=['GET'])
def health_check():
    """Health check endpoint"""
    return jsonify({
        'status': 'ok',
        'service': 'transaction-service-python',
        'port': PORT,
        'language': 'Python',
        'framework': 'Flask'
    })

@app.route('/transactions/between/<user_id1>/<user_id2>', methods=['GET'])
@authenticate_token
def get_transactions_between_users(user_id1, user_id2):
    """Get transactions between two specific users"""
    try:
        # Filter transactions between the two users
        between_transactions = [
            tx for tx in transactions 
            if (tx['sender_id'] == user_id1 and tx['receiver_id'] == user_id2) or
               (tx['sender_id'] == user_id2 and tx['receiver_id'] == user_id1)
        ]
        
        # Sort by creation date (newest first)
        between_transactions.sort(key=lambda x: x['created_at'], reverse=True)
        
        return jsonify({
            'transactions': between_transactions,
            'count': len(between_transactions),
            'user_id1': user_id1,
            'user_id2': user_id2
        })
        
    except Exception as e:
        logger.error(f'Get transactions between users error: {e}')
        return jsonify({'error': 'Internal server error'}), 500

@app.route('/users/initialize', methods=['POST'])
def initialize_user():
    """Initialize user in transaction system (called by user service)"""
    try:
        data = request.get_json()
        user_id = data.get('userId')
        phone_number = data.get('phoneNumber')
        name = data.get('name')
        
        if not user_id or not phone_number or not name:
            return jsonify({'error': 'Missing required fields'}), 400
        
        # Add user to our local cache
        users[phone_number] = {
            'id': user_id,
            'name': name,
            'phoneNumber': phone_number
        }
        
        logger.info(f'Initialized user in transaction system: {user_id}')
        
        return jsonify({
            'message': 'User initialized in transaction system',
            'userId': user_id
        }), 201
        
    except Exception as e:
        logger.error(f'Initialize user error: {e}')
        return jsonify({'error': 'Internal server error'}), 500

if __name__ == '__main__':
    logger.info(f'Starting Transaction Service (Python/Flask) on port {PORT}')
    app.run(host='0.0.0.0', port=PORT, debug=True)
