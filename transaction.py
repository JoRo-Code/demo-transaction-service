from fastapi import FastAPI, HTTPException, Depends, BackgroundTasks
from pydantic import BaseModel
from typing import List, Optional, Dict, Any
from datetime import datetime, timedelta
from enum import Enum
import httpx
import asyncio
import os
import uuid
import re
from decimal import Decimal

# Service URLs - would come from environment variables in real app
USER_SERVICE_URL = os.getenv("USER_SERVICE_URL", "http://user-service:3001")
PAYMENT_SERVICE_URL = os.getenv("PAYMENT_SERVICE_URL", "http://payment-service:3002")

app = FastAPI(title="Transaction Service", version="1.0.0")


# Data models
class TransactionStatus(str, Enum):
    PENDING = "pending"
    AUTHORIZED = "authorized"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TransactionType(str, Enum):
    TRANSFER = "transfer"
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"


class Transaction(BaseModel):
    id: str
    sender_id: str
    receiver_id: str
    amount: Decimal
    currency: str = "SEK"
    description: Optional[str] = None
    status: TransactionStatus
    transaction_type: TransactionType
    authorization_id: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    completed_at: Optional[datetime] = None


class CreateTransferRequest(BaseModel):
    sender_phone: str
    receiver_phone: str
    amount: Decimal
    description: Optional[str] = None


class AuthorizedPaymentRequest(BaseModel):
    authorization_id: str
    user_id: str
    amount: Decimal
    currency: str
    description: Optional[str] = None


class CapturedPaymentRequest(BaseModel):
    authorization_id: str
    capture_id: str
    amount: Decimal
    captured_at: datetime


class UserInitializeRequest(BaseModel):
    user_id: str
    phone_number: str


# Mock transaction storage
mock_transactions: List[Transaction] = [
    Transaction(
        id="txn_abc123",
        sender_id="usr_123456789",
        receiver_id="usr_987654321",
        amount=Decimal("150.00"),
        currency="SEK",
        description="Lunch money",
        status=TransactionStatus.COMPLETED,
        transaction_type=TransactionType.TRANSFER,
        authorization_id="auth_xyz789",
        created_at=datetime.now() - timedelta(days=2),
        updated_at=datetime.now() - timedelta(days=2),
        completed_at=datetime.now() - timedelta(days=2),
    ),
    Transaction(
        id="txn_def456",
        sender_id="usr_987654321",
        receiver_id="usr_123456789",
        amount=Decimal("75.50"),
        currency="SEK",
        description="Coffee",
        status=TransactionStatus.COMPLETED,
        transaction_type=TransactionType.TRANSFER,
        authorization_id="auth_uvw456",
        created_at=datetime.now() - timedelta(days=1),
        updated_at=datetime.now() - timedelta(days=1),
        completed_at=datetime.now() - timedelta(days=1),
    ),
]


# GET /transactions/user/{user_id}/recent - Get user's recent transactions
@app.get("/transactions/user/{user_id}/recent")
async def get_user_recent_transactions(user_id: str, limit: int = 10):
    """Get recent transactions for a user"""

    # Validate user exists by calling user service
    if not await validate_user_exists(user_id):
        raise HTTPException(status_code=404, detail="User not found")

    # Filter transactions for this user (sender or receiver)
    user_transactions = [
        tx
        for tx in mock_transactions
        if tx.sender_id == user_id or tx.receiver_id == user_id
    ]

    # Sort by creation date (most recent first) and limit
    recent_transactions = sorted(
        user_transactions, key=lambda tx: tx.created_at, reverse=True
    )[:limit]

    # Enrich transactions with user details from user service
    enriched_transactions = []
    for tx in recent_transactions:
        enriched_tx = await enrich_transaction_with_user_details(tx)
        enriched_transactions.append(enriched_tx)

    return {
        "transactions": enriched_transactions,
        "count": len(enriched_transactions),
        "user_id": user_id,
    }


# POST /transactions/transfer - Create a new money transfer
@app.post("/transactions/transfer")
async def create_transfer(
    request: CreateTransferRequest, background_tasks: BackgroundTasks
):
    """Create a new money transfer between users"""

    # Validate Swedish phone number format
    if not validate_swedish_phone_number(
        request.sender_phone
    ) or not validate_swedish_phone_number(request.receiver_phone):
        raise HTTPException(
            status_code=400, detail="Invalid Swedish phone number format"
        )

    if request.sender_phone == request.receiver_phone:
        raise HTTPException(status_code=400, detail="Cannot transfer money to yourself")

    if request.amount <= 0:
        raise HTTPException(status_code=400, detail="Transfer amount must be positive")

    # Get sender and receiver details from user service
    sender = await get_user_by_phone(request.sender_phone)
    if not sender:
        raise HTTPException(status_code=404, detail="Sender not found")

    receiver = await get_user_by_phone(request.receiver_phone)
    if not receiver:
        raise HTTPException(status_code=404, detail="Receiver not found")

    # Check if sender has sufficient balance via payment service
    sender_balance = await get_user_balance(sender["id"])
    if not sender_balance or sender_balance["balance"] < float(request.amount):
        raise HTTPException(
            status_code=400,
            detail=f"Insufficient funds. Available: {sender_balance['balance'] if sender_balance else 0} SEK",
        )

    # Get sender's default payment method from payment service
    payment_methods = await get_user_payment_methods(sender["id"])
    default_payment_method = next(
        (pm for pm in payment_methods if pm.get("isDefault", False)), None
    )

    if not default_payment_method:
        raise HTTPException(status_code=400, detail="No payment method available")

    # Create transaction record
    transaction = Transaction(
        id=generate_transaction_id(),
        sender_id=sender["id"],
        receiver_id=receiver["id"],
        amount=request.amount,
        currency="SEK",
        description=request.description
        or f"Transfer to {receiver['firstName']} {receiver['lastName']}",
        status=TransactionStatus.PENDING,
        transaction_type=TransactionType.TRANSFER,
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )

    mock_transactions.append(transaction)

    # Authorize payment asynchronously
    background_tasks.add_task(
        process_transfer_authorization,
        transaction.id,
        sender["id"],
        float(request.amount),
        default_payment_method["id"],
    )

    return {
        "transaction_id": transaction.id,
        "status": transaction.status,
        "sender": {
            "id": sender["id"],
            "phone": sender["phoneNumber"],
            "name": f"{sender['firstName']} {sender['lastName']}",
        },
        "receiver": {
            "id": receiver["id"],
            "phone": receiver["phoneNumber"],
            "name": f"{receiver['firstName']} {receiver['lastName']}",
        },
        "amount": transaction.amount,
        "currency": transaction.currency,
        "created_at": transaction.created_at,
    }


# GET /transactions/{transaction_id} - Get transaction details
@app.get("/transactions/{transaction_id}")
async def get_transaction(transaction_id: str):
    """Get detailed information about a specific transaction"""

    transaction = next(
        (tx for tx in mock_transactions if tx.id == transaction_id), None
    )
    if not transaction:
        raise HTTPException(status_code=404, detail="Transaction not found")

    # Enrich with user details
    enriched_transaction = await enrich_transaction_with_user_details(transaction)

    return enriched_transaction


# GET /transactions/between/{user1_id}/{user2_id} - Get transactions between two users
@app.get("/transactions/between/{user1_id}/{user2_id}")
async def get_transactions_between_users(user1_id: str, user2_id: str, limit: int = 20):
    """Get transaction history between two specific users"""

    # Validate both users exist
    if not await validate_user_exists(user1_id) or not await validate_user_exists(
        user2_id
    ):
        raise HTTPException(status_code=404, detail="One or both users not found")

    # Find transactions between these users
    between_transactions = [
        tx
        for tx in mock_transactions
        if (tx.sender_id == user1_id and tx.receiver_id == user2_id)
        or (tx.sender_id == user2_id and tx.receiver_id == user1_id)
    ]

    # Sort by creation date and limit
    recent_between = sorted(
        between_transactions, key=lambda tx: tx.created_at, reverse=True
    )[:limit]

    # Enrich with user details
    enriched_transactions = []
    for tx in recent_between:
        enriched_tx = await enrich_transaction_with_user_details(tx)
        enriched_transactions.append(enriched_tx)

    return {
        "transactions": enriched_transactions,
        "count": len(enriched_transactions),
        "user1_id": user1_id,
        "user2_id": user2_id,
    }


# PUT /transactions/{transaction_id}/cancel - Cancel a pending transaction
@app.put("/transactions/{transaction_id}/cancel")
async def cancel_transaction(transaction_id: str):
    """Cancel a pending transaction"""

    transaction = next(
        (tx for tx in mock_transactions if tx.id == transaction_id), None
    )
    if not transaction:
        raise HTTPException(status_code=404, detail="Transaction not found")

    if transaction.status != TransactionStatus.PENDING:
        raise HTTPException(
            status_code=400, detail="Can only cancel pending transactions"
        )

    # Update transaction status
    transaction.status = TransactionStatus.CANCELLED
    transaction.updated_at = datetime.now()

    # If there's an authorization, release the funds via payment service
    if transaction.authorization_id:
        await release_authorization(transaction.authorization_id)

    return {
        "transaction_id": transaction.id,
        "status": transaction.status,
        "cancelled_at": transaction.updated_at,
    }


# POST /users/initialize - Initialize transaction history for new user
@app.post("/users/initialize")
async def initialize_user_transactions(request: UserInitializeRequest):
    """Initialize transaction history for a newly created user"""

    # Validate Swedish phone number format
    if not validate_swedish_phone_number(request.phone_number):
        raise HTTPException(
            status_code=400, detail="Invalid Swedish phone number format"
        )

    # In a real app, would create user transaction profile
    # For now, just log the initialization
    print(
        f"Initialized transaction profile for user {request.user_id} with phone {request.phone_number}"
    )

    return {
        "message": "User transaction profile initialized",
        "user_id": request.user_id,
        "phone_number": request.phone_number,
        "initialized_at": datetime.now(),
    }


# POST /payments/authorized - Handle payment authorization from payment service
@app.post("/payments/authorized")
async def handle_payment_authorized(request: AuthorizedPaymentRequest):
    """Handle notification that a payment has been authorized"""

    # Find the transaction with this authorization
    transaction = next(
        (
            tx
            for tx in mock_transactions
            if tx.authorization_id == request.authorization_id
        ),
        None,
    )

    if not transaction:
        # Create transaction if it doesn't exist (edge case)
        transaction = Transaction(
            id=generate_transaction_id(),
            sender_id=request.user_id,
            receiver_id="unknown",  # Would be resolved later
            amount=request.amount,
            currency=request.currency,
            description=request.description,
            status=TransactionStatus.AUTHORIZED,
            transaction_type=TransactionType.TRANSFER,
            authorization_id=request.authorization_id,
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        mock_transactions.append(transaction)
    else:
        # Update existing transaction
        transaction.status = TransactionStatus.AUTHORIZED
        transaction.authorization_id = request.authorization_id
        transaction.updated_at = datetime.now()

    # Request payment capture from payment service
    await capture_payment(request.authorization_id, float(request.amount))

    return {
        "message": "Payment authorization processed",
        "transaction_id": transaction.id,
        "authorization_id": request.authorization_id,
    }


# POST /payments/captured - Handle payment capture from payment service
@app.post("/payments/captured")
async def handle_payment_captured(request: CapturedPaymentRequest):
    """Handle notification that a payment has been captured"""

    # Find the transaction with this authorization
    transaction = next(
        (
            tx
            for tx in mock_transactions
            if tx.authorization_id == request.authorization_id
        ),
        None,
    )

    if not transaction:
        raise HTTPException(
            status_code=404, detail="Transaction not found for this authorization"
        )

    # Complete the transaction
    transaction.status = TransactionStatus.COMPLETED
    transaction.completed_at = request.captured_at
    transaction.updated_at = datetime.now()

    # Notify both users about completed transaction
    await notify_users_transaction_completed(transaction)

    return {
        "message": "Payment capture processed",
        "transaction_id": transaction.id,
        "capture_id": request.capture_id,
        "completed_at": transaction.completed_at,
    }


# GET /transactions/stats/{user_id} - Get transaction statistics for user
@app.get("/transactions/stats/{user_id}")
async def get_user_transaction_stats(user_id: str, days: int = 30):
    """Get transaction statistics for a user over specified days"""

    if not await validate_user_exists(user_id):
        raise HTTPException(status_code=404, detail="User not found")

    cutoff_date = datetime.now() - timedelta(days=days)

    # Filter transactions for this user within time period
    user_transactions = [
        tx
        for tx in mock_transactions
        if (tx.sender_id == user_id or tx.receiver_id == user_id)
        and tx.created_at >= cutoff_date
        and tx.status == TransactionStatus.COMPLETED
    ]

    # Calculate statistics
    sent_transactions = [tx for tx in user_transactions if tx.sender_id == user_id]
    received_transactions = [
        tx for tx in user_transactions if tx.receiver_id == user_id
    ]

    total_sent = sum(float(tx.amount) for tx in sent_transactions)
    total_received = sum(float(tx.amount) for tx in received_transactions)

    return {
        "user_id": user_id,
        "period_days": days,
        "total_transactions": len(user_transactions),
        "sent": {
            "count": len(sent_transactions),
            "total_amount": total_sent,
            "currency": "SEK",
        },
        "received": {
            "count": len(received_transactions),
            "total_amount": total_received,
            "currency": "SEK",
        },
        "net_amount": total_received - total_sent,
    }


# Helper functions


async def validate_user_exists(user_id: str) -> bool:
    """Validate that a user exists by calling the user service"""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{USER_SERVICE_URL}/users/validate",
                json={"userId": user_id},
                headers={"X-Service-Auth": "transaction-service-secret"},
            )
            if response.status_code == 200:
                data = response.json()
                return data.get("valid", False)
    except Exception as e:
        print(f"Error validating user: {e}")
    return False


async def get_user_by_phone(phone_number: str) -> Optional[Dict[str, Any]]:
    """Get user details by phone number from user service"""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{USER_SERVICE_URL}/users/{phone_number}",
                headers={"X-Service-Auth": "transaction-service-secret"},
            )
            if response.status_code == 200:
                data = response.json()
                return data.get("user")
    except Exception as e:
        print(f"Error getting user by phone: {e}")
    return None


async def get_user_balance(user_id: str) -> Optional[Dict[str, Any]]:
    """Get user balance from payment service"""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{PAYMENT_SERVICE_URL}/users/{user_id}/balance",
                headers={"X-Service-Auth": "transaction-service-secret"},
            )
            if response.status_code == 200:
                return response.json()
    except Exception as e:
        print(f"Error getting user balance: {e}")
    return None


async def get_user_payment_methods(user_id: str) -> List[Dict[str, Any]]:
    """Get user payment methods from payment service"""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{PAYMENT_SERVICE_URL}/users/{user_id}/payment-methods",
                headers={"X-Service-Auth": "transaction-service-secret"},
            )
            if response.status_code == 200:
                data = response.json()
                return data.get("paymentMethods", [])
    except Exception as e:
        print(f"Error getting payment methods: {e}")
    return []


async def authorize_payment(
    user_id: str, amount: float, payment_method_id: str, description: str
) -> Optional[str]:
    """Authorize a payment via payment service"""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{PAYMENT_SERVICE_URL}/payments/authorize",
                json={
                    "userId": user_id,
                    "amount": amount,
                    "currency": "SEK",
                    "paymentMethodId": payment_method_id,
                    "description": description,
                },
                headers={"X-Service-Auth": "transaction-service-secret"},
            )
            if response.status_code == 200:
                data = response.json()
                return data.get("authorizationId")
    except Exception as e:
        print(f"Error authorizing payment: {e}")
    return None


async def capture_payment(authorization_id: str, amount: float):
    """Capture an authorized payment via payment service"""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{PAYMENT_SERVICE_URL}/payments/capture/{authorization_id}",
                json={"amount": amount},
                headers={"X-Service-Auth": "transaction-service-secret"},
            )
            return response.status_code == 200
    except Exception as e:
        print(f"Error capturing payment: {e}")
        return False


async def release_authorization(authorization_id: str):
    """Release an authorization via payment service"""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{PAYMENT_SERVICE_URL}/payments/release/{authorization_id}",
                headers={"X-Service-Auth": "transaction-service-secret"},
            )
            return response.status_code == 200
    except Exception as e:
        print(f"Error releasing authorization: {e}")
        return False


async def enrich_transaction_with_user_details(
    transaction: Transaction,
) -> Dict[str, Any]:
    """Enrich transaction with user details from user service"""
    try:
        # Get sender details
        sender_details = await get_user_details(transaction.sender_id)
        receiver_details = await get_user_details(transaction.receiver_id)

        return {
            "id": transaction.id,
            "amount": float(transaction.amount),
            "currency": transaction.currency,
            "description": transaction.description,
            "status": transaction.status,
            "transaction_type": transaction.transaction_type,
            "created_at": transaction.created_at,
            "completed_at": transaction.completed_at,
            "sender": sender_details,
            "receiver": receiver_details,
        }
    except Exception as e:
        print(f"Error enriching transaction: {e}")
        return transaction.dict()


async def get_user_details(user_id: str) -> Dict[str, Any]:
    """Get user details by ID from user service"""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{USER_SERVICE_URL}/users/validate",
                json={"userId": user_id},
                headers={"X-Service-Auth": "transaction-service-secret"},
            )
            if response.status_code == 200:
                data = response.json()
                if data.get("valid"):
                    return data.get("user", {})
    except Exception as e:
        print(f"Error getting user details: {e}")

    return {"id": user_id, "name": "Unknown User"}


async def notify_users_transaction_completed(transaction: Transaction):
    """Notify both users that transaction is completed"""
    # In real app, would send push notifications or emails
    # For now, just log
    print(
        f"Transaction {transaction.id} completed: {transaction.sender_id} -> {transaction.receiver_id}, {transaction.amount} SEK"
    )


async def process_transfer_authorization(
    transaction_id: str, sender_id: str, amount: float, payment_method_id: str
):
    """Background task to process transfer authorization"""
    try:
        # Authorize payment
        auth_id = await authorize_payment(
            sender_id,
            amount,
            payment_method_id,
            f"Transfer via transaction {transaction_id}",
        )

        if auth_id:
            # Update transaction with authorization ID
            transaction = next(
                (tx for tx in mock_transactions if tx.id == transaction_id), None
            )
            if transaction:
                transaction.authorization_id = auth_id
                transaction.status = TransactionStatus.AUTHORIZED
                transaction.updated_at = datetime.now()
        else:
            # Authorization failed
            transaction = next(
                (tx for tx in mock_transactions if tx.id == transaction_id), None
            )
            if transaction:
                transaction.status = TransactionStatus.FAILED
                transaction.updated_at = datetime.now()

    except Exception as e:
        print(f"Error processing transfer authorization: {e}")
        # Mark transaction as failed
        transaction = next(
            (tx for tx in mock_transactions if tx.id == transaction_id), None
        )
        if transaction:
            transaction.status = TransactionStatus.FAILED
            transaction.updated_at = datetime.now()


def validate_swedish_phone_number(phone_number: str) -> bool:
    """Validate Swedish phone number format"""
    # Swedish phone number format: +46XXXXXXXXX or 07XXXXXXXX
    swedish_phone_regex = r"^(\+46|0)7[0-9]{8}$"
    return bool(re.match(swedish_phone_regex, phone_number))


def generate_transaction_id() -> str:
    """Generate unique transaction ID"""
    return f"txn_{uuid.uuid4().hex[:12]}"


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=3003)
