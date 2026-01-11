from extensions import db
from datetime import datetime

# ==================== TABEL GAMBAR PRODUK ====================
class ProductImage(db.Model):
    __tablename__ = 'product_image'
    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('product.id'), nullable=False)
    image_name = db.Column(db.String(200), nullable=False)
    display_order = db.Column(db.Integer, default=0)
    color_variant = db.Column(db.String(100))  # Link foto ke warna spesifik


# ==================== TABEL VARIAN PRODUK (WARNA + STORAGE) ====================
class ProductVariant(db.Model):
    __tablename__ = 'product_variant'
    
    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('product.id'), nullable=False)
    
    # Detail varian
    color_name = db.Column(db.String(100))   # "Midnight Black"
    color_code = db.Column(db.String(20))    # "#1a1a1a"
    storage = db.Column(db.String(50))       # "256GB"
    
    # Stock & harga
    stock = db.Column(db.Integer, default=0)
    price_modifier = db.Column(db.Integer, default=0)  # KEEP: Untuk backward compatibility
    price = db.Column(db.Integer)  # Harga final varian
    sku = db.Column(db.String(100), unique=True)
    
    # Status
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    def get_final_price(self):
        """Return price jika ada, atau base_price + modifier"""
        if self.price:
            return self.price
        return self.product.price + self.price_modifier


# ==================== TABEL SPESIFIKASI PRODUK ====================
class ProductSpecification(db.Model):
    __tablename__ = 'product_specification'
    
    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('product.id'), nullable=False)
    
    spec_key = db.Column(db.String(100), nullable=False)
    spec_value = db.Column(db.String(500), nullable=False)
    display_order = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


# ==================== TABEL ULASAN / REVIEW PRODUK ====================
class Review(db.Model):
    __tablename__ = 'review'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey('product.id'), nullable=False)
    order_id = db.Column(db.String(100), db.ForeignKey('order.order_id'), nullable=False) # 1 Pesanan = 1 Review
    rating = db.Column(db.Integer, nullable=False) # Angka 1-5
    comment = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationship ke User (pembeli)
    user = db.relationship('User', backref='reviews')


# ==================== TABEL PRODUK UTAMA ====================
class Product(db.Model):
    __tablename__ = 'product'
    
    id = db.Column(db.Integer, primary_key=True)
    seller_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    name = db.Column(db.String(150))
    brand = db.Column(db.String(100))
    price = db.Column(db.Integer)  # Base price
    condition = db.Column(db.String(50))
    description = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    image = db.Column(db.String(200))
    is_active = db.Column(db.Boolean, default=True)
    total_stock = db.Column(db.Integer, default=0)
    view_count = db.Column(db.Integer, default=0)
    
    # ==================== RELATIONSHIPS ====================
    seller = db.relationship('User', backref='products', foreign_keys=[seller_id])
    carts = db.relationship('Cart', cascade="all, delete-orphan")
    additional_images = db.relationship('ProductImage', backref='product', cascade="all, delete-orphan")
    variants = db.relationship('ProductVariant', backref='product', cascade="all, delete-orphan", lazy='dynamic')
    specifications = db.relationship('ProductSpecification', backref='product', cascade="all, delete-orphan", lazy='dynamic')
    
    # ✅ TAMBAHKAN INI: Agar produk bisa panggil semua ulasannya
    reviews = db.relationship('Review', backref='product', cascade="all, delete-orphan")
    
    # ==================== HELPER METHODS ====================
    
    def get_rating_avg(self):
        """Hitung rata-rata rating produk ini"""
        if not self.reviews:
            return 0
        total = sum(r.rating for r in self.reviews)
        return round(total / len(self.reviews), 1)

    def get_colors(self):
        """Mengambil daftar warna unik dengan gambarnya"""
        colors_dict = {}
        # ✅ PERBAIKAN: Tambahkan .all()
        for variant in self.variants.filter_by(is_active=True).all():
            if variant.color_name not in colors_dict:
                # Filter gambar berdasarkan warna
                color_images = [
                    img for img in self.additional_images 
                    if img.color_variant == variant.color_name
                ]
                colors_dict[variant.color_name] = {
                    'name': variant.color_name,
                    'code': variant.color_code,
                    'images': color_images,
                    'image_count': len(color_images)
                }
        return list(colors_dict.values())
    
    def get_storages(self):
        """Mengambil daftar storage unik dari varian yang aktif"""
        storages = set()
        # ✅ PERBAIKAN: Panggil .all() untuk execute query
        for variant in self.variants.filter_by(is_active=True).all():
            if variant.storage:
                storages.add(variant.storage)
        return sorted(list(storages))
    
    def get_specs_dict(self):
        specs = self.specifications.order_by(ProductSpecification.display_order).all()
        return {spec.spec_key: spec.spec_value for spec in specs}
    
    def has_stock(self):
        if self.variants.count() > 0:
            return any(v.stock > 0 for v in self.variants)
        return self.total_stock > 0
    
    def get_variant(self, color_name, storage):
        return self.variants.filter_by(color_name=color_name, storage=storage).first()
    
    def get_price_range(self):
        variants = list(self.variants)
        if not variants:
            return (self.price, self.price)
        prices = [v.get_final_price() for v in variants if v.stock > 0]
        if not prices:
            return (self.price, self.price)
        return (min(prices), max(prices))