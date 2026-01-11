from extensions import db
from datetime import datetime

class Voucher(db.Model):
    __tablename__ = 'voucher'
    id = db.Column(db.Integer, primary_key=True)
    seller_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True) # Null kalau admin yang buat
    code = db.Column(db.String(20), unique=True, nullable=False)
    
    # Detail Potongan
    discount_value = db.Column(db.Integer, nullable=False)
    min_purchase = db.Column(db.Integer, default=0)
    
    # Sistem Budget
    total_budget = db.Column(db.Integer, nullable=False) # Contoh: 10jt
    used_budget = db.Column(db.Integer, default=0) # Sudah kepakai berapa rupiah
    
    # Batasan Kuota Global (Stok voucher yang bisa diklaim/didapat)
    quota = db.Column(db.Integer, nullable=False)
    used_count = db.Column(db.Integer, default=0) # Sudah berapa lembar yang diklaim user
    
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    expired_at = db.Column(db.DateTime, nullable=False)
    is_active = db.Column(db.Boolean, default=True)

    # Relasi balik ke User (Penjual)
    seller = db.relationship('User', backref='vouchers')

    @property
    def remaining_budget(self):
        return self.total_budget - self.used_budget

    @property
    def remaining_quota(self):
        return self.quota - self.used_count

# ✅ TABEL BARU: Dompet Voucher Pembeli
class UserVoucher(db.Model):
    __tablename__ = 'user_voucher'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    voucher_id = db.Column(db.Integer, db.ForeignKey('voucher.id'), nullable=False)
    
    # Status per lembar
    is_used = db.Column(db.Boolean, default=False)
    order_id = db.Column(db.String(100), nullable=True) # Mencatat dipakai di transaksi mana
    
    claimed_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationship agar gampang tarik data voucher asli dari objek UserVoucher
    voucher = db.relationship('Voucher', backref='user_claims')

    def __repr__(self):
        return f'<UserVoucher {self.id} - User {self.user_id} - Code {self.voucher.code}>'