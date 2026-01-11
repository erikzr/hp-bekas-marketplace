from app import app
from models.user import User

with app.app_context():
    users = User.query.all()
    print("\n=== DAFTAR USER ===")
    for u in users:
        print(f"ID: {u.id}, Username: {u.username}, Role: {u.role}, Status: {u.seller_status}")
    
    admin = User.query.filter_by(role='admin').first()
    if admin:
        print(f"\n✅ Ada admin: {admin.username}")
    else:
        print("\n❌ Tidak ada admin!")