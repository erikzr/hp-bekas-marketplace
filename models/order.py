# models/order.py - VERSI LENGKAP GABUNGAN

from extensions import db
from datetime import datetime

class Order(db.Model):
    __tablename__ = 'order'
    
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.String(100), unique=True, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey('product.id'), nullable=False)
    variant_id = db.Column(db.Integer, db.ForeignKey('product_variant.id'), nullable=True)
    seller_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    
    quantity = db.Column(db.Integer, default=1)
    total_price = db.Column(db.Integer, nullable=False)
    
    snap_token = db.Column(db.String(255))
    status = db.Column(db.String(20), default='pending')
    
    # ✅ FIELD BARU UNTUK CHECKOUT PAGE (TAMBAHIN INI!)
    shipping_info = db.Column(db.Text)  # JSON string untuk alamat lengkap
    payment_method = db.Column(db.String(50))  # gopay, ovo, bca_va, dll
    voucher_code = db.Column(db.String(50))  # Kode voucher yang dipakai
    discount_amount = db.Column(db.Integer, default=0)  # Jumlah diskon
    shipping_fee = db.Column(db.Integer, default=0)  # Ongkir
    tax_amount = db.Column(db.Integer, default=0)  # Pajak
    
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # ✅ RELATIONSHIPS (INI SUDAH BENAR!)
    buyer = db.relationship('User', foreign_keys=[user_id], backref='purchases')
    seller = db.relationship('User', foreign_keys=[seller_id], backref='sales')
    product = db.relationship('Product')
    variant = db.relationship('ProductVariant')
    
    def __repr__(self):
        return f'<Order {self.order_id}>'