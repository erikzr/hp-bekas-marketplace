from flask_login import UserMixin
from datetime import datetime
from extensions import db

class User(db.Model, UserMixin):
    __tablename__ = 'user'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password = db.Column(db.String(200), nullable=False)
    role = db.Column(db.String(20), default='pembeli')
    seller_status = db.Column(db.String(20), default='none')
    is_active = db.Column(db.Boolean, default=True)
    force_reset = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    deletion_requested_at = db.Column(db.DateTime, nullable=True)
    deletion_reason = db.Column(db.Text, nullable=True)

class BroadcastMessage(db.Model):
    __tablename__ = 'broadcast_message'
    id = db.Column(db.Integer, primary_key=True)
    seller_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey('product.id'), nullable=True)
    content = db.Column(db.Text, nullable=False)
    target_group = db.Column(db.String(50)) 
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    seller = db.relationship('User', backref='broadcasts')

class Follow(db.Model):
    __tablename__ = 'follow'
    id = db.Column(db.Integer, primary_key=True)
    follower_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False) # ID Pembeli
    seller_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)   # ID Penjual/Toko
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    follower = db.relationship('User', foreign_keys=[follower_id], backref='following_list')
    seller = db.relationship('User', foreign_keys=[seller_id], backref='follower_list')

# ==========================================
# TABEL BARU: BUKU ALAMAT (ADDRESS BOOK)
# ==========================================
class Address(db.Model):
    __tablename__ = 'address'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    label = db.Column(db.String(50), default='Rumah') # Contoh: Rumah, Kantor, Kos
    recipient_name = db.Column(db.String(100), nullable=False)
    phone = db.Column(db.String(20), nullable=False)
    full_address = db.Column(db.Text, nullable=False)
    city = db.Column(db.String(100), nullable=False)
    postal_code = db.Column(db.String(10), nullable=False)
    is_default = db.Column(db.Boolean, default=False) # Menandai alamat utama
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relasi balik ke User
    user = db.relationship('User', backref='addresses')