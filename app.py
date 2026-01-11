# --- Library Standar Python ---
import os
import re
import uuid
from datetime import datetime
from dotenv import load_dotenv
load_dotenv()  # Load environment variables dari file .env

# --- Framework Flask & Ekstensi ---
from flask import Flask, render_template, request, redirect, url_for, flash, session, jsonify, make_response
from flask_login import login_required, current_user
from flask_migrate import Migrate
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from markupsafe import escape, Markup

# --- Library Pihak Ketiga (Payment Gateway) ---
import midtransclient # Library untuk integrasi pembayaran otomatis
from flask import request, jsonify

# --- Inisialisasi Extensions (Shared Objects) ---
# Memanggil object db dan login_manager dari file extensions agar tidak terjadi circular import
from extensions import db, login_manager
from models.voucher import Voucher
# --- Import Database Models ---
# Mengimpor struktur tabel database dari folder models
from models.product import Product, ProductImage, ProductVariant, ProductSpecification
from models.user import User, BroadcastMessage, Follow, Address
from models.order import Order
# ============================================================
# KONFIGURASI APLIKASI & KEAMANAN SISTEM
# ============================================================
# --- Inisialisasi Utama & Keamanan Sesi ---
app = Flask(__name__)
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'fallback-secret-key')
app.config['SESSION_COOKIE_HTTPONLY'] = True # Mencegah script luar mencuri cookie (Anti-XSS)

# --- Konfigurasi Database (Jalur Absolut agar tidak error saat dipindah) ---
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DB_PATH = os.path.join(BASE_DIR, 'instance', 'app.db')
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + DB_PATH
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False # Mematikan overhead sistem yang tidak perlu

# --- Custom Filters (Untuk mempercantik tampilan HTML) ---

@app.template_filter('rupiah')
def rupiah_filter(value):
    """Mengubah angka mentah menjadi format mata uang Rupiah (Contoh: 10000 -> 10.000)"""
    try:
        angka = int(value)
        return "{:,.0f}".format(angka).replace(',', '.')
    except:
        return value

@app.template_filter('nl2br')
def nl2br_filter(s):
    """Menjaga format teks deskripsi agar baris baru (\n) terbaca sebagai <br> di browser"""
    if not s: return ""
    safe_text = escape(s) # Netralkan karakter berbahaya sebelum diproses
    result = re.sub(r'\r\n|\r|\n', '<br>', safe_text)
    return Markup(result) # Tandai sebagai teks aman untuk dirender HTML

@app.template_filter('timeago')
def timeago_filter(date):
    """Filter sederhana untuk menampilkan waktu berlalu (misal: 2 jam yang lalu)"""
    if not date: return ""
    now = datetime.now()
    diff = now - date
    
    if diff.days > 0:
        return f"{diff.days} hari yang lalu"
    seconds = diff.seconds
    if seconds < 60:
        return "baru saja"
    if seconds < 3600:
        return f"{seconds // 60} menit yang lalu"
    return f"{seconds // 3600} jam yang lalu"

# --- Sistem Keamanan Unggah File (Image Validation) ---
UPLOAD_FOLDER = os.path.join(app.root_path, 'static', 'uploads')
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024 # Batasi ukuran file max 2MB (Cegah server penuh)

ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp', 'gif'}

def allowed_file(filename):
    """Fungsi Validasi: Hanya mengizinkan file dengan ekstensi gambar yang sudah ditentukan"""
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

# --- Konfigurasi Payment Gateway (Midtrans Sandbox) ---
# Mengaktifkan mesin simulator pembayaran otomatis
# ✅ Ambil config dari file .env
core_api = midtransclient.CoreApi(
    is_production=os.getenv('MIDTRANS_IS_PRODUCTION', 'False') == 'True',
    server_key=os.getenv('MIDTRANS_SERVER_KEY'),
    client_key=os.getenv('MIDTRANS_CLIENT_KEY')
)


@app.template_filter('cart_count')
def cart_count_filter(user_id):
    """Menghitung jumlah JENIS produk berbeda di keranjang (bukan total quantity)"""
    if not user_id:
        return 0
    count = Cart.query.filter_by(user_id=user_id).count()
    return count

# =====================
# HELPER FUNCTIONS
# =====================
def parse_price(price_str):
    if not price_str:
        return 0
    # Menghapus titik dan koma agar jadi angka murni
    return int(str(price_str).replace('.', '').replace(',', '').strip())

def format_rupiah(angka):
    """
    1500000 -> 1.500.000
    """
    return f"{int(angka):,}".replace(",", ".")

# =====================
# INIT EXTENSIONS
# =====================
db.init_app(app)
migrate = Migrate(app, db)

login_manager.init_app(app)
login_manager.login_view = 'auth.login'

# =====================
# MODEL & ROUTES 
# =====================

# --- MODEL CART (FIX RELATIONSHIP CONFLICT) ---
class Cart(db.Model):
    __tablename__ = 'cart'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey('product.id'), nullable=False)
    variant_id = db.Column(db.Integer, db.ForeignKey('product_variant.id'), nullable=True)
    quantity = db.Column(db.Integer, default=1)
    
    # ✅ FIX: Tambahkan baris ini agar relasi 'user' dikenali
    user = db.relationship('User', backref='carts')

    # ✅ FIX: Tambahkan overlaps parameter
    product = db.relationship('Product', overlaps="carts,product_details")
    variant = db.relationship('ProductVariant')
    
# --- BLUEPRINT (Hanya sekali saja!) ---
from routes.auth import auth_bp
app.register_blueprint(auth_bp)

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# =====================================================
# HELPER FUNCTION: Update Stock & Auto Archive
# =====================================================
def update_stock_and_check_archive(variant_id, quantity_sold):
    """
    Update stok varian setelah checkout berhasil.
    Auto-archive produk jika semua varian stok = 0
    
    Args:
        variant_id: ID varian yang dibeli
        quantity_sold: Jumlah yang terjual
    
    Returns:
        bool: True jika berhasil, False jika gagal
    """
    try:
        # 1. Ambil varian
        variant = ProductVariant.query.get(variant_id)
        if not variant:
            print(f"ERROR: Variant {variant_id} not found")
            return False
        
        # 2. Kurangi stok varian
        if variant.stock < quantity_sold:
            print(f"ERROR: Insufficient stock (have {variant.stock}, need {quantity_sold})")
            return False
        
        variant.stock -= quantity_sold
        print(f"Variant {variant.id} stock reduced: {variant.stock + quantity_sold} -> {variant.stock}")
        
        # 3. Jika stok varian = 0, nonaktifkan varian
        if variant.stock == 0:
            variant.is_active = False
            print(f"Variant {variant.id} AUTO-ARCHIVED (stock = 0)")
        
        # 4. Update total_stock produk
        product = Product.query.get(variant.product_id)
        if product:
            # Hitung ulang total stok dari semua varian
            total_stock = db.session.query(
                db.func.sum(ProductVariant.stock)
            ).filter(
                ProductVariant.product_id == product.id,
                ProductVariant.is_active == True
            ).scalar() or 0
            
            product.total_stock = total_stock
            print(f"Product {product.id} total stock updated: {total_stock}")
            
            # 5. AUTO-ARCHIVE PRODUK jika semua varian habis
            if total_stock == 0:
                product.is_active = False
                print(f"PRODUCT {product.id} AUTO-ARCHIVED (all variants out of stock)")
        
        db.session.commit()
        return True
        
    except Exception as e:
        db.session.rollback()
        print(f"ERROR updating stock: {str(e)}")
        import traceback
        traceback.print_exc()
        return False

# =====================
# HOME (BERANDA + FILTER PRODUK AKTIF)
# =====================
@app.route('/')
@login_required
def home():
    # GANTI .all() menjadi .filter_by(is_active=True).all()
    # Ini kuncinya supaya barang yang "Disembunyikan" tidak muncul di Beranda
    products = Product.query.filter_by(is_active=True).all()

    # Tips: Gunakan filter '| rupiah' yang kita buat tadi di HTML 
    # supaya tidak perlu pusing parse_price lagi di sini.
    # Tapi kalau mau tetap pakai numeric_price untuk fitur JS lain, biarkan saja:
    for p in products:
        p.numeric_price = p.price # Karena di DB kita sudah simpan dalam bentuk angka (int)

    return render_template('index.html', products=products)

# =====================
# ROUTE PROFIL USER (VERSI DOMPET VOUCHER)
# =====================
@app.route('/profile')
@login_required
def profile():
    """
    Menampilkan profil user dan isi dompet voucher yang sudah diklaim.
    Voucher dikelompokkan agar muncul badge jumlah (akumulasi).
    """
    try:
        from sqlalchemy import func
        from datetime import datetime
        from models.voucher import Voucher, UserVoucher # Import model baru
        
        # 1. Hitung total pesanan user
        order_count = Order.query.filter_by(user_id=current_user.id).count()

        # 2. QUERY SAKTI: Ambil voucher dari dompet (UserVoucher) yang belum dipakai
        # Kita gabungkan (JOIN) ke tabel Voucher utama untuk ambil nama, diskon, dll.
        vouchers_grouped = db.session.query(
            Voucher.code,
            Voucher.discount_value,
            Voucher.expired_at,
            Voucher.min_purchase,
            func.count(UserVoucher.id).label('jumlah_stok') # Menghitung total per lembar
        ).join(UserVoucher, Voucher.id == UserVoucher.voucher_id)\
         .filter(
            UserVoucher.user_id == current_user.id,
            UserVoucher.is_used == False,        # Belum terpakai
            Voucher.is_active == True,           # Master voucher masih aktif
            Voucher.expired_at > datetime.now()  # Belum expired
        ).group_by(
            Voucher.code, 
            Voucher.discount_value, 
            Voucher.expired_at, 
            Voucher.min_purchase
        ).order_by(Voucher.expired_at.asc()).all()

        # 3. Kirim ke template profile.html
        # Pastikan nama variabelnya 'available_vouchers' agar sesuai dengan HTML lu
        return render_template('profile.html', 
                               user=current_user, 
                               order_count=order_count, 
                               available_vouchers=vouchers_grouped)

    except Exception as e:
        print(f"ERROR DI PROFILE: {str(e)}")
        import traceback
        traceback.print_exc()
        flash("Gagal memuat data dompet voucher, Puh!", "danger")
        return redirect(url_for('home'))
# =====================
# AJUKAN JADI PENJUAL 
# =====================
@app.route('/apply-seller')
@login_required
def apply_seller():
    # 1. Kita izinkan daftar hanya jika statusnya 'none' (baru) 
    #    ATAU 'rejected' (daftar ulang setelah ditolak)
    if current_user.seller_status in ['none', 'rejected']:
        # Update status jadi pending agar muncul lagi di Dashboard Admin
        current_user.seller_status = 'pending'
        db.session.commit()

        return jsonify({
            "status": "success", 
            "message": "Pengajuan terkirim! Tunggu admin acc ya, Puh. 😎"
        })

    # 2. Kalau statusnya sudah 'pending' (sedang antre) 
    #    atau 'approved' (sudah jadi penjual), baru kita kasih peringatan
    return jsonify({
        "status": "warning", 
        "message": "Sabar Puh, pengajuan kamu lagi diproses atau sudah aktif!"
    })

# ============================================================
# ADMIN - DASHBOARD (Halaman Utama Admin)
# ============================================================
@app.route('/admin/dashboard')
@login_required
def admin_dashboard():
    if current_user.role != 'admin':
        return "Akses ditolak", 403
    
    # Hanya ambil user yang sedang mengajukan jadi penjual (pending)
    users_pending = User.query.filter_by(seller_status='pending').all()
    
    # Arahkan ke folder templates/admin/
    return render_template('admin/dashboard.html', pending=users_pending)


# ============================================================
# ADMIN - KELOLA SEMUA AKUN (Tabel Semua User)
# ============================================================
@app.route('/admin/users')
@login_required
def admin_users():
    if current_user.role != 'admin':
        return "Akses ditolak", 403
    
    # Ambil semua user tanpa kecuali
    all_users = User.query.all()
    
    # Arahkan ke folder templates/admin/
    return render_template('admin/users.html', users=all_users)


# ============================================================
# ADMIN - MONITORING PENJUAL (Daftar Penjual Aktif)
# ============================================================
@app.route('/admin/sellers')
@login_required
def admin_sellers():
    if current_user.role != 'admin':
        return "Akses ditolak", 403
    
    # Hanya ambil yang sudah resmi jadi penjual
    sellers = User.query.filter_by(role='penjual', seller_status='approved').all()
    
    # Arahkan ke folder templates/admin/
    return render_template('admin/sellers.html', sellers=sellers)


# ============================================================
# ADMIN - LOGIKA (APPROVE, REJECT, TOGGLE, RESET)
# ============================================================

@app.route('/admin/approve/<int:user_id>')
@login_required
def admin_approve(user_id):
    if current_user.role != 'admin': return "Ditolak", 403
    user = User.query.get(user_id)
    if user:
        user.role = 'penjual'
        user.seller_status = 'approved'
        db.session.commit()
    return redirect(url_for('admin_dashboard'))

@app.route('/admin/reject/<int:user_id>')
@login_required
def admin_reject(user_id):
    if current_user.role != 'admin': return "Ditolak", 403
    user = User.query.get(user_id)
    if user:
        user.seller_status = 'rejected'
        db.session.commit()
    return redirect(url_for('admin_dashboard'))

@app.route('/admin/toggle-user/<int:user_id>')
@login_required
def toggle_user(user_id):
    if current_user.role != 'admin': return "Ditolak", 403
    user = User.query.get(user_id)
    if user and user.role != 'admin' and user.id != current_user.id:
        user.is_active = not user.is_active
        db.session.commit()
    return redirect(url_for('admin_users'))

@app.route('/admin/reset-password/<int:user_id>')
@login_required
def admin_reset_password(user_id):
    if current_user.role != 'admin': return "Ditolak", 403
    user = User.query.get(user_id)
    if user and user.role != 'admin':
        user.password = generate_password_hash('123456')
        db.session.commit()
        flash(f'Password {user.username} direset ke 123456', 'success')
    return redirect(url_for('admin_users'))

# ============================================================
# HALAMAN RESET PASSWORD 
# ============================================================
@app.route('/reset-password', methods=['GET', 'POST'])
@login_required
def reset_password():
    if request.method == 'POST':
        password_lama = request.form.get('old_password')
        password_baru = request.form.get('new_password')
        konfirmasi = request.form.get('confirm_password')

        # 1. Cek apakah password lama yang dimasukkan user itu BENAR
        # Kita bandingkan password lama (input) dengan password yang ada di DB (current_user.password)
        if not check_password_hash(current_user.password, password_lama):
            flash('Password lama salah, Puh! Coba ingat-ingat lagi.', 'danger')
            return redirect(url_for('reset_password'))

        # 2. Cek apakah password baru & konfirmasi sudah sama
        if password_baru != konfirmasi:
            flash('Konfirmasi password baru tidak cocok!', 'danger')
            return redirect(url_for('reset_password'))

        # 3. PROSES UPDATE KE DATABASE (Ini yang tadi hilang!)
        # Kita hash (acak) password barunya biar aman
        current_user.password = generate_password_hash(password_baru)
        
        # 4. Kalau Sepuh punya fitur force_reset, kita matikan karena user sudah ganti
        if hasattr(current_user, 'force_reset'):
            current_user.force_reset = False
        
        # 5. SIMPAN KE DATABASE
        db.session.commit()
        
        flash('Password berhasil diperbarui! Sekarang baru bisa login pakai password baru.', 'success')
        return redirect(url_for('profile'))

    return render_template('reset_password.html')

# =====================================================
# SELLER DASHBOARD - TAMPILKAN STATUS ARCHIVED
# =====================================================
@app.route('/seller/dashboard')
@login_required
def seller_dashboard():
    """
    Dashboard penjual dengan info produk, profit, dan JUMLAH FOLLOWERS
    """
    if current_user.role != 'penjual' or current_user.seller_status != 'approved':
        flash('Anda belum jadi penjual resmi. Tunggu admin approve!', 'warning')
        return redirect(url_for('profile'))

    # 1. Hitung Jumlah Followers (Data Baru)
    total_followers = Follow.query.filter_by(seller_id=current_user.id).count()

    # Ambil semua produk
    my_products = Product.query.filter_by(seller_id=current_user.id).all()
    
    # Pisahkan produk aktif dan archived
    produk_aktif = [p for p in my_products if p.is_active]
    produk_archived = [p for p in my_products if not p.is_active]
    
    total_produk = len(my_products)
    
    # Statistik terjual
    total_terjual = db.session.query(db.func.sum(Order.quantity)).filter(
        Order.seller_id == current_user.id, 
        Order.status == 'paid'
    ).scalar() or 0
    
    # Total keuntungan
    total_profit = db.session.query(db.func.sum(Order.total_price)).filter(
        Order.seller_id == current_user.id, 
        Order.status == 'paid'
    ).scalar() or 0
    
    # Di keranjang pembeli
    di_keranjang = db.session.query(db.func.sum(Cart.quantity)).join(Product).filter(
        Product.seller_id == current_user.id
    ).scalar() or 0

    # Data grafik bulanan
    from sqlalchemy import extract
    tahun_sekarang = datetime.now().year
    nama_bulan = ['Jan', 'Feb', 'Mar', 'Apr', 'Mei', 'Jun', 
                  'Jul', 'Agu', 'Sep', 'Okt', 'Nov', 'Des']
    
    data_bulanan = []
    for bulan in range(1, 13):
        profit_bulan = db.session.query(db.func.sum(Order.total_price)).filter(
            Order.seller_id == current_user.id,
            Order.status == 'paid',
            extract('year', Order.created_at) == tahun_sekarang,
            extract('month', Order.created_at) == bulan
        ).scalar() or 0
        data_bulanan.append(profit_bulan)

    # ✅ Masukkan 'followers=total_followers' ke dalam render_template
    return render_template('seller/dashboard.html', 
                           products=my_products,
                           produk_aktif=produk_aktif,
                           produk_archived=produk_archived,
                           total=total_produk,
                           aktif=len(produk_aktif),
                           nonaktif=len(produk_archived),
                           terjual=total_terjual,
                           keranjang=di_keranjang,
                           profit=total_profit,
                           followers=total_followers, # <-- Ini yang dipanggil di HTML nanti
                           grafik_bulan=nama_bulan,
                           grafik_data=data_bulanan)

# =====================================================
# SELLER - TOMBOL RE-ACTIVATE (MANUAL)
# =====================================================
@app.route('/seller/reactivate-product/<int:product_id>')
@login_required
def reactivate_product(product_id):
    """
    Manual reactivate produk (jika masih ada stok)
    """
    product = Product.query.get_or_404(product_id)
    
    # Proteksi
    if product.seller_id != current_user.id:
        flash("Akses ditolak!", "danger")
        return redirect(url_for('seller_dashboard'))

    # Hitung stok
    total_stock = db.session.query(
        db.func.sum(ProductVariant.stock)
    ).filter(
        ProductVariant.product_id == product.id,
        ProductVariant.is_active == True
    ).scalar() or 0
    
    if total_stock > 0:
        product.is_active = True
        product.total_stock = total_stock
        db.session.commit()
        flash(f'{product.name} berhasil ditampilkan kembali! (Stok: {total_stock})', 'success')
    else:
        flash(f'{product.name} tidak bisa diaktifkan karena stok = 0. Edit stok dulu!', 'warning')
    
    return redirect(url_for('seller_dashboard'))

# ==========================================
# SELLER - TAMBAH PRODUK (FULL SECURE + VARIANTS)
# ==========================================
@app.route('/seller/add-product', methods=['GET', 'POST'])
@login_required
def add_product():
    if current_user.role != 'penjual' or current_user.seller_status != 'approved':
        return redirect(url_for('profile'))

    if request.method == 'POST':
        import json
        import base64  # ← TAMBAH BARIS INI!
        
        # ===== 1. EXTRACT DATA DASAR =====
        brand = request.form.get('brand')
        name = request.form.get('name')
        condition = request.form.get('condition')
        price_raw = request.form.get('price')
        description = request.form.get('description')
        
        # ===== 2. EXTRACT DATA VARIAN (JSON) =====
        colors_json = request.form.get('colors', '[]')
        storages_json = request.form.get('storages', '[]')
        variants_json = request.form.get('variants', '[]')
        specs_json = request.form.get('specifications', '[]')
        
        # Parse JSON
        colors = json.loads(colors_json) if colors_json else []
        storages = json.loads(storages_json) if storages_json else []
        variants = json.loads(variants_json) if variants_json else []
        specs = json.loads(specs_json) if specs_json else []

        # ===== 3. VALIDASI INPUT =====
        if not all([brand, name, condition, price_raw]):
            flash('Data dasar wajib diisi!', 'danger')
            return redirect(request.url)

        if not colors or not storages or not variants:
            flash('Minimal 1 warna, 1 storage, dan isi stok!', 'warning')
            return redirect(request.url)

        # Validasi total stok
        total_stock = sum(v.get('stock', 0) for v in variants)
        if total_stock == 0:
            flash('Total stok tidak boleh 0!', 'danger')
            return redirect(request.url)

        try:
            # ===== 4. SIMPAN PRODUK UTAMA =====
            new_product = Product(
                seller_id=current_user.id,
                brand=brand,
                name=name,
                condition=condition,
                price=int(price_raw),
                total_stock=total_stock,
                description=description,
                is_active=True
            )
            db.session.add(new_product)
            db.session.flush()

            # ===== 5. SIMPAN GAMBAR PER WARNA =====
            # Struktur: {color_name: [image1.jpg, image2.jpg]}
            color_images_map = {}
            
            for color in colors:
                color_name = color.get('name')
                # Convert base64 images back to files
                images_base64 = color.get('images', [])
                
                saved_images = []
                for idx, img_data in enumerate(images_base64):
                    # Extract base64 data
                    header, encoded = img_data.split(',', 1)
                    data = base64.b64decode(encoded)
                    
                    # Generate filename
                    ext = 'jpg'
                    if 'png' in header:
                        ext = 'png'
                    
                    unique_name = f"p{new_product.id}_{color_name.replace(' ', '_')}_{idx}_{int(datetime.now().timestamp())}.{ext}"
                    file_path = os.path.join(app.config['UPLOAD_FOLDER'], unique_name)
                    
                    # Save file
                    with open(file_path, 'wb') as f:
                        f.write(data)
                    
                    saved_images.append(unique_name)
                    
                    # First image of first color = main product image
                    if idx == 0 and color == colors[0]:
                        new_product.image = unique_name
                    
                    # Save to gallery
                    db.session.add(ProductImage(
                        product_id=new_product.id,
                        image_name=unique_name,
                        display_order=idx,
                        color_variant=color_name
                    ))
                
                color_images_map[color_name] = saved_images

            # ===== 6. SIMPAN VARIAN =====
            for variant_data in variants:
                if variant_data.get('stock', 0) > 0:  # Only save if has stock
                    color_name = variant_data.get('color')
                    storage = variant_data.get('storage')
                    stock = variant_data.get('stock', 0)
                    price_adjustment = variant_data.get('priceAdjustment', 0)
                    
                    # Find color data
                    color_obj = next((c for c in colors if c['name'] == color_name), None)
                    color_code = color_obj.get('code', '#000000') if color_obj else '#000000'
                    
                    # Calculate final price
                    final_price = int(price_raw) + price_adjustment
                    
                    variant = ProductVariant(
                        product_id=new_product.id,
                        color_name=color_name,
                        color_code=color_code,
                        storage=storage,
                        stock=stock,
                        price=final_price,
                        is_active=True
                    )
                    
                    # Generate SKU
                    brand_code = brand[:3].upper()
                    model_code = ''.join(filter(str.isalnum, name[:6])).upper()
                    color_code_short = color_name[:3].upper()
                    storage_code = storage.replace('GB', '').replace('TB', 'T')
                    
                    variant.sku = f"{brand_code}{model_code}-{color_code_short}-{storage_code}-{new_product.id}"
                    
                    db.session.add(variant)

            # ===== 7. SIMPAN SPESIFIKASI =====
            for idx, spec in enumerate(specs):
                if spec.get('key') and spec.get('value'):
                    db.session.add(ProductSpecification(
                        product_id=new_product.id,
                        spec_key=spec['key'],
                        spec_value=spec['value'],
                        display_order=idx
                    ))

            # ===== 8. COMMIT SEMUA =====
            db.session.commit()
            flash('🎉 Produk berhasil ditambahkan dengan varian lengkap!', 'success')
            return redirect(url_for('seller_dashboard'))

        except Exception as e:
            db.session.rollback()
            print(f"ERROR ADD PRODUCT: {str(e)}")
            flash(f'Gagal simpan data: {str(e)}', 'danger')
            return redirect(request.url)

    return render_template('seller/add_product.html')

# ==========================================
# SELLER - EDIT PRODUK (FULL VERSION - SUPPORT VARIAN)
# ==========================================
@app.route('/seller/edit-product/<int:product_id>', methods=['GET', 'POST'])
@login_required
def seller_edit_product(product_id):
    """
    Edit produk lengkap dengan varian, foto, dan spesifikasi
    """
    # Cari produk atau 404
    product = Product.query.get_or_404(product_id)
    
    # Proteksi IDOR
    if product.seller_id != current_user.id:
        flash("Akses ditolak, ini bukan barang kamu!", "danger")
        return redirect(url_for('seller_dashboard'))
    
    if request.method == 'POST':
        import json
        import base64
        
        try:
            # ===== 1. UPDATE DATA DASAR =====
            product.brand = request.form.get('brand')
            product.name = request.form.get('name')
            product.condition = request.form.get('condition')
            product.price = int(request.form.get('price'))
            product.description = request.form.get('description')
            
            # ===== 2. UPDATE FOTO UTAMA =====
            main_photo = request.files.get('image')
            if main_photo and main_photo.filename != '':
                if allowed_file(main_photo.filename):
                    filename = secure_filename(main_photo.filename)
                    unique_name = f"main_{product.id}_{int(datetime.now().timestamp())}_{filename}"
                    main_photo.save(os.path.join(app.config['UPLOAD_FOLDER'], unique_name))
                    
                    # Hapus foto lama
                    if product.image:
                        old_path = os.path.join(app.config['UPLOAD_FOLDER'], product.image)
                        if os.path.exists(old_path):
                            os.remove(old_path)
                    
                    product.image = unique_name
            
            # ===== 3. HAPUS FOTO GALERI YANG DIMINTA =====
            deleted_images = request.form.get('deleted_images', '')
            if deleted_images:
                deleted_ids = [int(x) for x in deleted_images.split(',') if x]
                for img_id in deleted_ids:
                    img = ProductImage.query.get(img_id)
                    if img and img.product_id == product.id:
                        # Hapus file fisik
                        file_path = os.path.join(app.config['UPLOAD_FOLDER'], img.image_name)
                        if os.path.exists(file_path):
                            os.remove(file_path)
                        # Hapus dari database
                        db.session.delete(img)
            
            # ===== 4. TAMBAH FOTO GALERI BARU (MULTIPLE) =====
            new_files = request.files.getlist('images')
            current_images_count = ProductImage.query.filter_by(product_id=product.id).count()
            
            valid_new_files = [f for f in new_files if f.filename != '']
            if current_images_count + len(valid_new_files) > 12:
                flash(f"Maksimal 12 foto! Saat ini ada {current_images_count}.", "danger")
                return redirect(request.url)
            
            for i, file in enumerate(valid_new_files):
                if allowed_file(file.filename):
                    filename = secure_filename(file.filename)
                    unique_name = f"galeri_{product.id}_{i}_{int(datetime.now().timestamp())}_{filename}"
                    file.save(os.path.join(app.config['UPLOAD_FOLDER'], unique_name))
                    db.session.add(ProductImage(product_id=product.id, image_name=unique_name))
            
            # ===== 5. UPDATE VARIAN =====
            colors_json = request.form.get('colors', '[]')
            storages_json = request.form.get('storages', '[]')
            variants_json = request.form.get('variants', '[]')
            
            colors = json.loads(colors_json) if colors_json else []
            storages = json.loads(storages_json) if storages_json else []
            variants_data = json.loads(variants_json) if variants_json else []
            
            # Map existing variants by unique key
            existing_variants = {}
            for v in product.variants:
                key = f"{v.color_name}_{v.storage}"
                existing_variants[key] = v
            
            # Track processed variants
            processed_keys = set()
            
            # Process submitted variants
            for variant_data in variants_data:
                if variant_data.get('stock', 0) <= 0:
                    continue  # Skip variants with no stock
                
                color_name = variant_data.get('color')
                storage = variant_data.get('storage')
                stock = variant_data.get('stock', 0)
                price_adjustment = variant_data.get('priceAdjustment', 0)
                
                key = f"{color_name}_{storage}"
                processed_keys.add(key)
                
                # Find color data
                color_obj = next((c for c in colors if c['name'] == color_name), None)
                color_code = color_obj.get('code', '#000000') if color_obj else '#000000'
                
                # Calculate final price
                final_price = int(request.form.get('price')) + price_adjustment
                
                # Update or create variant
                if key in existing_variants:
                    # UPDATE existing variant
                    variant = existing_variants[key]
                    variant.color_code = color_code
                    variant.stock = stock
                    variant.price = final_price
                    variant.is_active = True
                else:
                    # CREATE new variant
                    variant = ProductVariant(
                        product_id=product.id,
                        color_name=color_name,
                        color_code=color_code,
                        storage=storage,
                        stock=stock,
                        price=final_price,
                        is_active=True
                    )
                    
                    # Generate SKU
                    brand_code = product.brand[:3].upper()
                    model_code = ''.join(filter(str.isalnum, product.name[:6])).upper()
                    color_code_short = color_name[:3].upper()
                    storage_code = storage.replace('GB', '').replace('TB', 'T')
                    variant.sku = f"{brand_code}{model_code}-{color_code_short}-{storage_code}-{product.id}"
                    
                    db.session.add(variant)
            
            # Deactivate variants that were removed
            for key, variant in existing_variants.items():
                if key not in processed_keys:
                    variant.is_active = False
                    variant.stock = 0
            
            # ===== 6. UPDATE/DELETE FOTO PER WARNA =====
            # Hapus foto lama yang tidak digunakan lagi
            old_images = ProductImage.query.filter_by(product_id=product.id).all()
            current_colors = {c['name'] for c in colors}
            
            for img in old_images:
                if img.color_variant and img.color_variant not in current_colors:
                    # Hapus file fisik
                    file_path = os.path.join(app.config['UPLOAD_FOLDER'], img.image_name)
                    if os.path.exists(file_path):
                        os.remove(file_path)
                    db.session.delete(img)
            
            # Tambah foto baru per warna
            for color in colors:
                color_name = color.get('name')
                images_base64 = color.get('images', [])
                
                # Cek apakah ada foto baru untuk warna ini
                if not images_base64 or all('uploads/' in img for img in images_base64):
                    continue  # Skip jika tidak ada foto baru (foto lama sudah ada)
                
                # Hapus foto lama untuk warna ini
                old_color_images = ProductImage.query.filter_by(
                    product_id=product.id,
                    color_variant=color_name
                ).all()
                
                for img in old_color_images:
                    file_path = os.path.join(app.config['UPLOAD_FOLDER'], img.image_name)
                    if os.path.exists(file_path):
                        os.remove(file_path)
                    db.session.delete(img)
                
                # Simpan foto baru
                for idx, img_data in enumerate(images_base64):
                    if 'uploads/' in img_data:
                        continue  # Skip existing images
                    
                    # Extract base64 data
                    header, encoded = img_data.split(',', 1)
                    data = base64.b64decode(encoded)
                    
                    # Generate filename
                    ext = 'jpg'
                    if 'png' in header:
                        ext = 'png'
                    
                    unique_name = f"p{product.id}_{color_name.replace(' ', '_')}_{idx}_{int(datetime.now().timestamp())}.{ext}"
                    file_path = os.path.join(app.config['UPLOAD_FOLDER'], unique_name)
                    
                    # Save file
                    with open(file_path, 'wb') as f:
                        f.write(data)
                    
                    # Save to gallery
                    db.session.add(ProductImage(
                        product_id=product.id,
                        image_name=unique_name,
                        display_order=idx,
                        color_variant=color_name
                    ))
            
            # ===== 7. UPDATE SPESIFIKASI =====
            specs_json = request.form.get('specifications', '[]')
            specs = json.loads(specs_json) if specs_json else []
            
            # Hapus spesifikasi lama
            ProductSpecification.query.filter_by(product_id=product.id).delete()
            
            # Tambah spesifikasi baru
            for idx, spec in enumerate(specs):
                if spec.get('key') and spec.get('value'):
                    db.session.add(ProductSpecification(
                        product_id=product.id,
                        spec_key=spec['key'],
                        spec_value=spec['value'],
                        display_order=idx
                    ))
            
            # ===== 8. UPDATE TOTAL STOCK & AUTO RE-ACTIVATE =====
            total_stock = db.session.query(
                db.func.sum(ProductVariant.stock)
            ).filter(
                ProductVariant.product_id == product.id,
                ProductVariant.is_active == True
            ).scalar() or 0
            
            product.total_stock = total_stock
            
            # Auto re-activate if has stock
            if total_stock > 0 and not product.is_active:
                product.is_active = True
                flash(f'✅ Produk diupdate dan OTOMATIS DITAMPILKAN KEMBALI (Stok: {total_stock})', 'success')
            elif total_stock == 0 and product.is_active:
                product.is_active = False
                flash('⚠️ Produk diupdate tapi stok habis, otomatis di-archive', 'warning')
            else:
                flash('Produk berhasil diupdate!', 'success')
            
            # ===== 9. COMMIT SEMUA =====
            db.session.commit()
            return redirect(url_for('seller_dashboard'))
            
        except Exception as e:
            db.session.rollback()
            print(f"ERROR EDIT PRODUCT: {str(e)}")
            import traceback
            traceback.print_exc()
            flash(f'Gagal update: {str(e)}', 'danger')
            return redirect(request.url)
    
    # ===== GET REQUEST - PREPARE DATA FOR FORM =====
    # Extract unique colors from variants
    colors_data = []
    seen_colors = {}
    
    for variant in product.variants:
        if variant.color_name not in seen_colors:
            # Get images for this color
            color_images = ProductImage.query.filter_by(
                product_id=product.id,
                color_variant=variant.color_name
            ).order_by(ProductImage.display_order).all()
            
            image_urls = [url_for('static', filename=f'uploads/{img.image_name}') for img in color_images]
            
            colors_data.append({
                'name': variant.color_name,
                'code': variant.color_code,
                'images': image_urls,
                'imageCount': len(image_urls)
            })
            seen_colors[variant.color_name] = True
    
    # Extract unique storages
    storages_data = []
    seen_storages = set()
    
    for variant in product.variants:
        if variant.storage not in seen_storages:
            storages_data.append(variant.storage)
            seen_storages.add(variant.storage)
    
    # Prepare variants data
    variants_data = []
    for variant in product.variants:
        price_adjustment = variant.price - product.price
        variants_data.append({
            'color': variant.color_name,
            'colorCode': variant.color_code,
            'storage': variant.storage,
            'stock': variant.stock,
            'priceAdjustment': price_adjustment,
            'enabled': variant.is_active
        })
    
    # Prepare specifications
    specs_data = []
    for spec in product.specifications:
        specs_data.append({
            'key': spec.spec_key,
            'value': spec.spec_value
        })
    
    return render_template('seller/edit_product.html', 
                          product=product,
                          colors=colors_data,
                          storages=storages_data,
                          variants=variants_data,
                          specifications=specs_data)

# =====================
# SELLER - HAPUS PRODUK
# =====================
@app.route('/seller/delete-product/<int:product_id>')
@login_required
def delete_product(product_id):
    product = Product.query.get_or_404(product_id)
    
    if product.seller_id != current_user.id:
        flash("Akses ditolak!", "danger")
        return redirect(url_for('seller_dashboard'))

    db.session.delete(product)
    db.session.commit()
    
    flash('Iklan berhasil dihapus!', 'success')
    return redirect(url_for('seller_dashboard'))

# =====================
# DETAIL PRODUK (FIX VERSION)
# =====================
@app.route('/product/<int:product_id>')
@login_required
def product_detail(product_id):
    try:
        product = Product.query.get_or_404(product_id)
        
        # 1. PROTEKSI: Produk nonaktif hanya bisa dilihat pemiliknya
        if not product.is_active and product.seller_id != current_user.id:
            flash("Produk tidak tersedia!", "warning")
            return redirect(url_for('home'))
        
        # 2. INCREMENT VIEW COUNT
        try:
            product.view_count = (product.view_count or 0) + 1
            db.session.commit()
        except:
            db.session.rollback()

        # 3. DATA REVIEW & RATING (WAJIB DIBUAT DULU SEBELUM DIKIRIM)
        from models.product import Review  # Import model Review
        reviews = Review.query.filter_by(product_id=product_id).order_by(Review.created_at.desc()).all()
        rating_avg = product.get_rating_avg() # Memanggil fungsi rata-rata di model Product

        # 4. DATA VARIAN
        variants = ProductVariant.query.filter_by(product_id=product.id, is_active=True).all()
        variants_json = [{
            'id': v.id,
            'color_name': v.color_name,
            'color_code': v.color_code,
            'storage': v.storage,
            'stock': v.stock,
            'price': v.price,
            'sku': v.sku,
            'is_active': v.is_active
        } for v in variants]
        
        # 5. DATA UNTUK UI (Colors, Storages, Specs, Images)
        colors_data = product.get_colors()
        storages_data = product.get_storages()
        specs_dict = product.get_specs_dict()
        
        all_images = []
        if product.image:
            all_images.append(product.image)
        gallery_images = ProductImage.query.filter_by(product_id=product.id).order_by(ProductImage.display_order).all()
        all_images.extend([img.image_name for img in gallery_images])
        
        total_stock = sum(v.stock for v in variants) if variants else product.total_stock or 0
        
        if variants:
            min_price = min(v.price for v in variants)
            max_price = max(v.price for v in variants)
            price_range = {'min': min_price, 'max': max_price}
        else:
            price_range = {'min': product.price, 'max': product.price}
        
        # 6. STATISTIK PENJUAL
        seller = product.seller
        seller_stats = {
            'total_products': Product.query.filter_by(seller_id=seller.id, is_active=True).count(),
            'total_sold': db.session.query(db.func.sum(Order.quantity)).filter(Order.seller_id == seller.id, Order.status == 'paid').scalar() or 0,
            'join_date_text': seller.created_at.strftime('%b %Y') if seller.created_at else 'Jan 2026',
            'rating': rating_avg, # Ambil dari rata-rata ulasan asli
            'total_reviews': len(reviews)
        }
        
        # 7. PRODUK TERKAIT
        related_products = Product.query.filter(Product.seller_id == seller.id, Product.id != product.id, Product.is_active == True).limit(6).all()
        similar_products = Product.query.filter(Product.brand == product.brand, Product.id != product.id, Product.is_active == True).limit(6).all()
        
        # 8. RENDER KE HTML (Pastikan semua variabel dikirim)
        return render_template('product_detail.html', 
                              product=product,
                              reviews=reviews,           # ✅ Data ulasan
                              rating_avg=rating_avg,     # ✅ Angka rating
                              colors=colors_data,
                              storages=storages_data,
                              specifications=specs_dict,
                              all_images=all_images,
                              total_stock=total_stock,
                              price_range=price_range,
                              seller_stats=seller_stats,
                              related_products=related_products,
                              similar_products=similar_products,
                              variants=variants_json)
    
    except Exception as e:
        print(f"ERROR di product_detail: {str(e)}") # Tanpa emoji biar nggak UnicodeError
        import traceback
        traceback.print_exc()
        flash(f"Terjadi kesalahan: {str(e)}", "danger")
        return redirect(url_for('home'))
# TAMBAHKAN ROUTE INI DI app.py (di bawah route product_detail)

# =====================================================
# STORE PROFILE - VERSI LENGKAP DENGAN VOUCHER TOKO
# =====================================================
@app.route('/store/<int:seller_id>')
@login_required
def store_profile(seller_id):
    """
    Halaman profil toko - menampilkan semua produk dan voucher eksklusif dari 1 penjual
    """
    try:
        # 1. Ambil data penjual
        seller = User.query.get_or_404(seller_id)
        
        # 2. Validasi apakah user ini memang penjual yang sudah di-approve
        if seller.role != 'penjual' or seller.seller_status != 'approved':
            flash('Toko tidak ditemukan atau belum aktif, Puh!', 'warning')
            return redirect(url_for('home'))
        
        # 3. Filter brand (dari query string untuk sidebar filter)
        selected_brand = request.args.get('brand', '')
        
        # 4. Ambil semua produk AKTIF dari penjual ini
        query = Product.query.filter_by(
            seller_id=seller_id,
            is_active=True
        )
        
        # Filter berdasarkan brand jika user memilih kategori tertentu
        if selected_brand:
            query = query.filter_by(brand=selected_brand)
        
        products = query.order_by(Product.created_at.desc()).all()
        
        # 5. Hitung jumlah produk per brand (untuk daftar di sidebar)
        from sqlalchemy import func
        brands_count = dict(
            db.session.query(
                Product.brand,
                func.count(Product.id)
            ).filter_by(
                seller_id=seller_id,
                is_active=True
            ).group_by(Product.brand).all()
        )
        
        # 6. Ambil Statistik toko (Total barang, terjual, ulasan)
        total_products = Product.query.filter_by(seller_id=seller_id, is_active=True).count()
        
        total_sold = db.session.query(func.sum(Order.quantity)).filter(
            Order.seller_id == seller_id,
            Order.status == 'paid'
        ).scalar() or 0
        
        total_reviews = db.session.query(func.count(Order.id)).filter(
            Order.seller_id == seller_id,
            Order.status == 'paid'
        ).scalar() or 0
        
        store_stats = {
            'total_products': total_products,
            'total_sold': total_sold,
            'total_reviews': total_reviews,
            'rating': 4.8  # Default sementara
        }

        # =====================================================
        # 7. ✅ LOGIC VOUCHER EKSKLUSIF TOKO (BARU)
        # =====================================================
        from datetime import datetime
        from models.voucher import Voucher
        
        # Ambil voucher yang:
        # - Milik toko ini (seller_id)
        # - Status aktif (is_active=True)
        # - Belum melewati tanggal expired
        # - Budget promosi masih ada (remaining_budget > discount_value)
        vouchers = Voucher.query.filter(
            Voucher.seller_id == seller_id,
            Voucher.is_active == True,
            Voucher.expired_at > datetime.now()
        ).all()
        
        # Filter manual untuk memastikan budget mencukupi
        # (Karena kita pakai properti @property di model, kita filter di list)
        active_store_vouchers = [v for v in vouchers if v.remaining_budget >= v.discount_value]

        # 8. Debug log ke Terminal
        print(f"\n{'='*60}")
        print(f"VISITING STORE: {seller.username}")
        print(f"{'='*60}")
        print(f"Total Products: {total_products}")
        print(f"Vouchers Found: {len(active_store_vouchers)}")
        print(f"{'='*60}\n")
        
        # 9. Kirim semua data ke store_profile.html
        return render_template('store_profile.html',
                              seller=seller,
                              products=products,
                              brands_count=brands_count,
                              selected_brand=selected_brand,
                              store_stats=store_stats,
                              vouchers=active_store_vouchers) # <-- DATA VOUCHER DIKIRIM KE SINI
    
    except Exception as e:
        print(f"\nERROR IN STORE PROFILE: {str(e)}\n")
        import traceback
        traceback.print_exc()
        flash(f'Terjadi kesalahan saat memuat toko: {str(e)}', 'danger')
        return redirect(url_for('home'))

@app.route('/follow/<int:seller_id>')
@login_required
def follow_seller(seller_id):
    """Logika Follow & Unfollow"""
    if seller_id == current_user.id:
        flash("Ngapain follow diri sendiri, Puh? �", "warning")
        return redirect(request.referrer)

    # Cek apakah sudah follow sebelumnya
    existing_follow = Follow.query.filter_by(
        follower_id=current_user.id, 
        seller_id=seller_id
    ).first()

    if existing_follow:
        db.session.delete(existing_follow) # Kalau udah ada, kita Unfollow
        db.session.commit()
        flash("Batal mengikuti toko.", "info")
    else:
        new_follow = Follow(follower_id=current_user.id, seller_id=seller_id)
        db.session.add(new_follow)
        db.session.commit()
        flash("Berhasil mengikuti toko! Cek promo terbaru nanti ya.", "success")
    
    return redirect(request.referrer)

# ==========================================
# API - HAPUS FOTO GALERI SATUAN (TANPA REFRESH)
# ==========================================
@app.route('/seller/delete-photo/<int:photo_id>', methods=['POST'])
@login_required
def delete_photo(photo_id):
    # 1. Cari data fotonya di tabel ProductImage
    photo = ProductImage.query.get_or_404(photo_id)
    
    # Ambil data produk untuk cek kepemilikan
    product = Product.query.get(photo.product_id)

    # 2. KEAMANAN: Cek apakah yang hapus beneran pemilik HP-nya?
    if not product or product.seller_id != current_user.id:
        return jsonify({"status": "error", "message": "Akses ditolak Puh! Ini bukan barang kamu."}), 403

    try:
        # 3. Hapus file fisiknya di folder static/uploads agar folder tidak penuh
        file_path = os.path.join(app.config['UPLOAD_FOLDER'], photo.image_name)
        if os.path.exists(file_path):
            os.remove(file_path)

        # 4. Hapus data dari database
        db.session.delete(photo)
        db.session.commit()

        return jsonify({"status": "success", "message": "Foto galeri berhasil dibuang!"})
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "message": "Gagal hapus file: " + str(e)}), 500

# ============================================================
# SELLER - TOMBOL ON/OFF (TOGGLE STATUS)
# ============================================================
@app.route('/seller/toggle-product/<int:product_id>')
@login_required
def toggle_product(product_id):
    # 1. Cari produknya
    product = Product.query.get_or_404(product_id)
    
    # 2. Proteksi: Pastikan yang klik adalah pemilik barangnya
    if product.seller_id != current_user.id:
        flash("Wah, jangan dimatiin punya orang lain dong Puh! 😂", "danger")
        return redirect(url_for('seller_dashboard'))

    # 3. BALIKKAN STATUS (Mantra: not)
    # Kalau True jadi False, kalau False jadi True
    product.is_active = not product.is_active
    db.session.commit()
    
    # 4. Kasih notifikasi biar Penjual tau sukses
    status_text = "DITAMPILKAN kembali" if product.is_active else "DISEMBUNYIKAN dari pembeli"
    flash(f"Produk {product.name} sekarang {status_text}!", "info")
    
    return redirect(url_for('seller_dashboard'))

# ============================================================
# CART ROUTES - MODERN VERSION (UNTUK KERANJANG BARU)
# ============================================================

# =====================
# HALAMAN KERANJANG (TAMPILAN UTAMA) - FIXED
# =====================
@app.route('/cart')
@login_required
def view_cart():
    cart_items = Cart.query.filter_by(user_id=current_user.id).all()
    
    total_harga = 0
    
    for item in cart_items:
        # ✅ PRIORITASKAN HARGA VARIAN
        if item.variant:
            # Gunakan harga dari varian yang dipilih
            item.numeric_price = item.variant.price
            print(f"Item: {item.product.name}")
            print(f"  Variant: {item.variant.color_name} - {item.variant.storage}")
            print(f"  Price: {item.numeric_price}")
            print(f"  Quantity: {item.quantity}")
        else:
            # Fallback ke harga produk jika tidak ada varian
            item.numeric_price = item.product.price
            print(f"Item: {item.product.name} (NO VARIANT)")
            print(f"  Price: {item.numeric_price}")
            print(f"  Quantity: {item.quantity}")
        
        total_harga += item.numeric_price * item.quantity
    
    print(f"\nTotal Harga Keranjang: Rp {total_harga:,}")
    
    return render_template('cart.html', items=cart_items, total=total_harga)

# =====================
# API: TAMBAH/KURANG QUANTITY (AJAX)
# =====================
@app.route('/api/cart/update/<int:item_id>/<action>')
@login_required
def api_update_cart(item_id, action):
    """
    Update quantity item di keranjang tanpa refresh
    """
    # Cari item berdasarkan ID dan user yang login
    item = Cart.query.filter_by(id=item_id, user_id=current_user.id).first()
    
    if not item:
        return jsonify({
            "status": "error", 
            "message": "Item tidak ditemukan"
        }), 404

    # Update quantity
    if action == 'increase':
        # ✅ CEK STOK VARIAN (jika ada)
        max_stock = item.variant.stock if item.variant else item.product.total_stock
        if item.quantity >= max_stock:
            return jsonify({
                "status": "error",
                "message": f"Stok maksimal {max_stock}"
            }), 400
        item.quantity += 1
    elif action == 'decrease':
        if item.quantity > 1:
            item.quantity -= 1
        else:
            return jsonify({
                "status": "error",
                "message": "Quantity minimal adalah 1"
            }), 400
    
    # Simpan ke database
    db.session.commit()
    
    # ✅ HITUNG HARGA BERDASARKAN VARIAN (JIKA ADA)
    if item.variant:
        price = item.variant.price
    else:
        price = item.product.price
    
    # Return data baru untuk update UI
    return jsonify({
        "status": "success",
        "new_qty": item.quantity,
        "product_price": price  # ✅ Harga sudah sesuai varian
    })


# =====================
# API: HAPUS ITEM SATUAN (AJAX)
# =====================
@app.route('/api/cart/remove/<int:item_id>', methods=['POST'])
@login_required
def api_remove_cart(item_id):
    """
    Hapus satu item dari keranjang
    
    Args:
        item_id: ID item di tabel Cart
    
    Returns:
        JSON dengan status success/error
    """
    # Cari item
    item = Cart.query.filter_by(id=item_id, user_id=current_user.id).first()
    
    if not item:
        return jsonify({
            "status": "error", 
            "message": "Item tidak ditemukan"
        }), 404
    
    # Hapus dari database
    db.session.delete(item)
    db.session.commit()
    
    return jsonify({
        "status": "success",
        "message": "Item berhasil dihapus dari keranjang"
    })


# =====================
# API: HAPUS BANYAK ITEM SEKALIGUS (AJAX)
# =====================
@app.route('/api/cart/remove-multiple', methods=['POST'])
@login_required
def api_remove_multiple():
    """
    Hapus beberapa item sekaligus (untuk fitur "Hapus yang dipilih")
    
    Body JSON:
        {
            "item_ids": [1, 2, 3, ...]
        }
    
    Returns:
        JSON dengan status & jumlah item yang dihapus
    """
    data = request.get_json()
    item_ids = data.get('item_ids', [])
    
    if not item_ids:
        return jsonify({
            "status": "error",
            "message": "Tidak ada item yang dipilih"
        }), 400
    
    # Hapus semua item yang dipilih (dengan validasi user_id)
    deleted_count = Cart.query.filter(
        Cart.id.in_(item_ids),
        Cart.user_id == current_user.id
    ).delete(synchronize_session=False)
    
    db.session.commit()
    
    return jsonify({
        "status": "success",
        "message": f"{deleted_count} item berhasil dihapus",
        "deleted_count": deleted_count
    })


# =====================
# API: HITUNG TOTAL ITEM (BADGE NAVBAR)
# =====================
@app.route('/api/cart/count')
@login_required
def api_cart_count():
    """
    Menghitung jumlah JENIS produk di keranjang (bukan total quantity)
    Untuk update badge di navbar
    
    Returns:
        JSON: {"count": 5}
    """
    count = Cart.query.filter_by(user_id=current_user.id).count()
    return jsonify({"count": count})


# =====================
# API: CHECKOUT BULK (PEMBAYARAN)
# =====================
@app.route('/api/checkout/bulk', methods=['POST'])
@login_required
def api_checkout_bulk():
    data = request.get_json()
    item_ids = data.get('item_ids', [])

    if not item_ids:
        return jsonify({
            "status": "error", 
            "message": "Pilih barang yang ingin dibeli"
        }), 400

    cart_items = Cart.query.filter(
        Cart.id.in_(item_ids), 
        Cart.user_id == current_user.id
    ).all()
    
    if not cart_items:
        return jsonify({
            "status": "error",
            "message": "Item tidak ditemukan di keranjang"
        }), 404
    
    # 🛑 VALIDASI: Cek barang penjual sendiri
    for item in cart_items:
        if item.product.seller_id == current_user.id:
            return jsonify({
                "status": "error",
                "message": f"Tidak bisa membeli produk sendiri: {item.product.name}"
            }), 400
    
    # Hitung total & siapkan data Midtrans
    total_amount = 0
    midtrans_items = []
    invoice_id = f"INV-{uuid.uuid4().hex[:6].upper()}"

    for item in cart_items:
        # ✅ GUNAKAN HARGA VARIAN (jika ada)
        if item.variant:
            price = item.variant.price or item.variant.get_final_price()
        else:
            price = item.product.price
            
        subtotal = price * item.quantity
        total_amount += subtotal
        
        # ✅ TAMBAHKAN INFO VARIAN DI NAMA ITEM
        item_name = item.product.name
        if item.variant:
            item_name += f" ({item.variant.color_name}, {item.variant.storage})"
        
        midtrans_items.append({
            "id": str(item.product.id),
            "price": price,  # ✅ Harga varian
            "quantity": item.quantity,
            "name": item_name
        })

    # Parameter Midtrans
    param = {
        "transaction_details": {
            "order_id": invoice_id, 
            "gross_amount": total_amount
        },
        "item_details": midtrans_items,
        "customer_details": {
            "first_name": current_user.username, 
            "email": current_user.email
        }
    }

    try:
        transaction = snap.create_transaction(param)
        
        # ✅ SIMPAN ORDER DENGAN VARIANT_ID & HARGA VARIAN
        for index, item in enumerate(cart_items):
            db_order_id = f"{invoice_id}-{index+1}" 
            
            # Hitung harga final
            if item.variant:
                final_price = item.variant.price or item.variant.get_final_price()
            else:
                final_price = item.product.price
            
            new_order = Order(
                order_id=db_order_id,
                user_id=current_user.id,
                product_id=item.product.id,
                variant_id=item.variant_id,  # ✅ SIMPAN VARIANT_ID
                seller_id=item.product.seller_id,
                quantity=item.quantity,
                total_price=final_price * item.quantity,  # ✅ Harga varian × qty
                snap_token=transaction['token'],
                status='pending'
            )
            db.session.add(new_order)
        
        db.session.commit()
        
        return jsonify({
            "status": "success", 
            "token": transaction['token'],
            "invoice_id": invoice_id
        })
        
    except Exception as e:
        db.session.rollback()
        print(f"ERROR CHECKOUT: {str(e)}")
        return jsonify({
            "status": "error", 
            "message": f"Gagal membuat transaksi: {str(e)}"
        }), 500


# =====================================================
# 1. CHECKOUT PAGE - VERSI DOMPET VOUCHER (AKUMULASI)
# =====================================================
@app.route('/checkout')
@login_required
def checkout_page():
    """
    Halaman checkout dengan sistem akumulasi voucher:
    - Voucher dikelompokkan berdasarkan kode yang sama (Group By).
    - Menampilkan jumlah stok per jenis voucher (Badge x3, x4, dll).
    - Hanya mengambil voucher dari dompet user (UserVoucher) yang belum dipakai.
    """
    # 1. Ambil item_ids dari query string
    item_ids_str = request.args.get('items', '')

    voucher_from_cart = request.args.get('voucher', '')
    
    if not item_ids_str:
        flash('Pilih barang yang ingin dibeli terlebih dahulu, Puh!', 'warning')
        return redirect(url_for('view_cart'))
    
    try:
        item_ids = [int(x) for x in item_ids_str.split(',') if x.strip()]
    except ValueError:
        flash('Data keranjang tidak valid', 'danger')
        return redirect(url_for('view_cart'))
    
    # 2. Ambil data items dari database (Relasi Product & Variant)
    from sqlalchemy.orm import joinedload
    cart_items = Cart.query.options(
        joinedload(Cart.product),
        joinedload(Cart.variant)
    ).filter(
        Cart.id.in_(item_ids),
        Cart.user_id == current_user.id
    ).all()
    
    if not cart_items:
        flash('Barang tidak ditemukan di keranjang', 'warning')
        return redirect(url_for('view_cart'))
    
    # 3. Hitung Subtotal Belanja
    subtotal = 0
    checkout_items = []
    for item in cart_items:
        price = item.variant.price if item.variant else item.product.price
        item_total = price * item.quantity
        subtotal += item_total
        checkout_items.append({
            'cart_id': item.id,
            'product_id': item.product.id,
            'product_name': item.product.name,
            'product_image': item.product.image,
            'variant_color': item.variant.color_name if item.variant else None,
            'variant_storage': item.variant.storage if item.variant else None,
            'price': price,
            'quantity': item.quantity,
            'subtotal': item_total
        })
    
    # 4. Biaya Tetap (Ongkir & Pajak)
    ongkir = 10000
    pajak = int(subtotal * 1 / 100) # Pajak 1%
    total_before_discount = subtotal + ongkir + pajak
    
    # 5. Ambil Alamat Pengiriman User
    user_addresses = Address.query.filter_by(user_id=current_user.id).order_by(Address.is_default.desc()).all()

    # 6. LOGIC AKUMULASI VOUCHER (GROUP BY UNTUK BADGE)
    from sqlalchemy import func
    from datetime import datetime
    from models.voucher import UserVoucher, Voucher 
    
    # Ambil voucher unik dari dompet, hitung jumlah per kodenya
    vouchers_grouped = db.session.query(
        Voucher.code,
        Voucher.discount_value,
        Voucher.expired_at,
        Voucher.min_purchase,
        func.count(UserVoucher.id).label('jumlah_stok')
    ).join(UserVoucher, Voucher.id == UserVoucher.voucher_id)\
     .filter(
        UserVoucher.user_id == current_user.id,
        UserVoucher.is_used == False,
        Voucher.is_active == True,
        Voucher.expired_at > datetime.now()
    ).group_by(
        Voucher.code, 
        Voucher.discount_value, 
        Voucher.expired_at,
        Voucher.min_purchase
    ).order_by(Voucher.expired_at.asc()).all()

    # 7. Daftar Metode Pembayaran
    payment_methods = [
        {'id': 'gopay', 'name': 'GoPay', 'icon': 'bi-wallet2', 'fee': 0},
        {'id': 'qris', 'name': 'QRIS', 'icon': 'bi-qr-code-scan', 'fee': 0},
        {'id': 'bca_va', 'name': 'BCA Virtual Account', 'icon': 'bi-bank', 'fee': 4000},
        {'id': 'bni_va', 'name': 'BNI Virtual Account', 'icon': 'bi-bank', 'fee': 4000},
        {'id': 'mandiri_va', 'name': 'Mandiri Virtual Account', 'icon': 'bi-bank', 'fee': 4000},
    ]
    
    return render_template('checkout.html',
                          items=checkout_items,
                          subtotal=subtotal,
                          ongkir=ongkir,
                          pajak=pajak,
                          pajak_persen=1,
                          total_before_discount=total_before_discount,
                          vouchers=vouchers_grouped,
                          payment_methods=payment_methods,
                          addresses=user_addresses,
                          user=current_user,
                          preselected_voucher=voucher_from_cart)  # ← TAMBAH INI


# =====================================================
# 2. PROCESS CHECKOUT - VERSI MULTI-VENDOR DISCOUNT (Sakti)
# =====================================================
@app.route('/api/checkout/process', methods=['POST'])
@login_required
def process_checkout():
    """
    Eksekusi Final dengan Multi-Vendor Logic:
    - FIFO: Ambil voucher tercepat expired.
    - Multi-Vendor: Diskon hanya memotong subtotal toko pemilik voucher.
    - Invoice: Rincian transparan di Midtrans.
    """
    try:
        data = request.get_json()
        cart_ids = data.get('cart_ids', [])
        shipping_address = data.get('shipping_address', {})
        voucher_code = data.get('voucher_code')
        payment_method = data.get('payment_method')
        
        if not cart_ids or not payment_method:
            return jsonify({'status': 'error', 'message': 'Data tidak lengkap!'}), 400
        
        from sqlalchemy.orm import joinedload
        cart_items = Cart.query.options(joinedload(Cart.product), joinedload(Cart.variant)).filter(
            Cart.id.in_(cart_ids), Cart.user_id == current_user.id
        ).all()
        
        if not cart_items:
            return jsonify({'status': 'error', 'message': 'Barang tidak ditemukan!'}), 404

        # --- 1. Kelompokkan Barang Berdasarkan Penjual (Multi-Vendor) ---
        items_by_seller = {}
        for item in cart_items:
            sid = item.product.seller_id
            if sid not in items_by_seller:
                items_by_seller[sid] = []
            items_by_seller[sid].append(item)

        # --- 2. Hitung Subtotal & Siapkan List Midtrans ---
        subtotal_seluruhnya = 0
        midtrans_items = []
        for item in cart_items:
            price = item.variant.price if item.variant else item.product.price
            subtotal_item = price * item.quantity
            subtotal_seluruhnya += subtotal_item
            midtrans_items.append({
                'id': f"P-{item.id}", 
                'price': price, 
                'quantity': item.quantity, 
                'name': item.product.name[:50]
            })

        # --- 3. Logic FIFO Voucher & Perhitungan Diskon per Toko ---
        diskon_akhir = 0
        rincian_promo = ""
        user_v = None
        
        if voucher_code:
            code_clean = voucher_code.upper().strip()
            from models.voucher import UserVoucher, Voucher
            from datetime import datetime
            
            # Cari voucher di dompet (FIFO)
            user_v = UserVoucher.query.join(Voucher).filter(
                UserVoucher.user_id == current_user.id,
                UserVoucher.is_used == False,
                Voucher.code == code_clean,
                Voucher.expired_at > datetime.now()
            ).order_by(Voucher.expired_at.asc()).first()

            if not user_v:
                return jsonify({'status': 'error', 'message': 'Voucher tidak tersedia di dompetmu!'}), 400

            target_seller_id = user_v.voucher.seller_id

            if target_seller_id:
                # ✅ VOUCHER MILIK TOKO TERTENTU
                if target_seller_id in items_by_seller:
                    # Hitung subtotal KHUSUS produk dari toko si pemilik voucher
                    subtotal_toko_target = sum((i.variant.price if i.variant else i.product.price) * i.quantity for i in items_by_seller[target_seller_id])
                    
                    if subtotal_toko_target >= user_v.voucher.min_purchase:
                        diskon_akhir = user_v.voucher.discount_value
                        rincian_promo = f"Diskon Toko {user_v.voucher.seller.username}"
                        
                        # Eksekusi pakai
                        user_v.is_used = True
                        user_v.voucher.used_budget += diskon_akhir
                        user_v.voucher.used_count += 1
                    else:
                        return jsonify({'status': 'error', 'message': f'Belanja di toko {user_v.voucher.seller.username} min. Rp {user_v.voucher.min_purchase:,}!'}), 400
                else:
                    return jsonify({'status': 'error', 'message': f'Voucher ini cuma buat toko {user_v.voucher.seller.username}, Puh!'}), 400
            else:
                # ✅ VOUCHER GLOBAL (ADMIN)
                if subtotal_seluruhnya >= user_v.voucher.min_purchase:
                    diskon_akhir = user_v.voucher.discount_value
                    rincian_promo = "Diskon Marketplace"
                    user_v.is_used = True
                    user_v.voucher.used_budget += diskon_akhir
                    user_v.voucher.used_count += 1
                else:
                    return jsonify({'status': 'error', 'message': f'Min. belanja voucher marketplace Rp {user_v.voucher.min_purchase:,}!'}), 400

        # --- 4. Kalkulasi Biaya Tetap & Total Akhir ---
        ongkir = 10000
        pajak = int(subtotal_seluruhnya * 1 / 100)
        payment_fee = 4000 if '_va' in payment_method else 0
        total_pembayaran = subtotal_seluruhnya + ongkir + pajak + payment_fee - diskon_akhir
        
        # Tambahkan komponen biaya ke Midtrans
        midtrans_items.append({'id': 'ONGKIR', 'price': ongkir, 'quantity': 1, 'name': 'Ongkos Kirim'})
        midtrans_items.append({'id': 'PAJAK', 'price': pajak, 'quantity': 1, 'name': 'Pajak Layanan (1%)'})
        if payment_fee > 0: midtrans_items.append({'id': 'FEE', 'price': payment_fee, 'quantity': 1, 'name': 'Biaya VA'})
        if diskon_akhir > 0: midtrans_items.append({'id': 'DISKON', 'price': -diskon_akhir, 'quantity': 1, 'name': f'PROMO: {rincian_promo}'})

        invoice_id = f"INV-{uuid.uuid4().hex[:8].upper()}"
        
        # --- 5. Request ke Midtrans Core API ---
        charge_params = {
            "payment_type": "bank_transfer" if "_va" in payment_method else payment_method,
            "transaction_details": {"order_id": invoice_id, "gross_amount": total_pembayaran},
            "item_details": midtrans_items,
            "customer_details": {"first_name": current_user.username, "email": current_user.email}
        }
        if payment_method == 'bca_va': charge_params["bank_transfer"] = {"bank": "bca"}
        elif payment_method == 'bni_va': charge_params["bank_transfer"] = {"bank": "bni"}
        elif payment_method == 'mandiri_va': charge_params["payment_type"] = "echannel"; charge_params["echannel"] = {"bill_info1": "Payment", "bill_info2": "HP Bekas"}

        charge_response = core_api.charge(charge_params)

        # --- 6. Simpan ke Database Order & Log Voucher ---
        import json
        for index, item in enumerate(cart_items):
            db_order_id = f"{invoice_id}-{index+1}"
            unit_price = item.variant.price if item.variant else item.product.price
            
            new_order = Order(
                order_id=db_order_id,
                user_id=current_user.id,
                product_id=item.product.id,
                variant_id=item.variant_id,
                seller_id=item.product.seller_id,
                quantity=item.quantity,
                total_price=unit_price * item.quantity,
                snap_token=charge_response.get('transaction_id'),
                status='pending',
                payment_method=payment_method,
                shipping_info=json.dumps(shipping_address),
                # Hanya catat keterangan voucher di baris pertama order
                voucher_code=voucher_code.upper() if (voucher_code and index == 0) else None,
                discount_amount=diskon_akhir if index == 0 else 0,
                shipping_fee=ongkir if index == 0 else 0,
                tax_amount=pajak if index == 0 else 0
            )
            db.session.add(new_order)
            
            # Ikat lembar voucher ke ID order (audit trail)
            if voucher_code and index == 0 and user_v:
                user_v.order_id = db_order_id

        db.session.commit()

        # --- 7. Response Balik ---
        payment_data = {
            'order_id': invoice_id, 
            'payment_method': payment_method, 
            'total_amount': total_pembayaran
        }

        # ✅ Ambil data VA/QR + SET BANK NAME
        if payment_method in ['bca_va', 'bni_va']:
            va_data = charge_response.get('va_numbers', [{}])[0]
            payment_data['va_number'] = va_data.get('va_number')
            payment_data['bank'] = va_data.get('bank', '').upper()  # BCA atau BNI
            
        elif payment_method == 'mandiri_va':
            payment_data['bill_key'] = charge_response.get('bill_key')
            payment_data['biller_code'] = charge_response.get('biller_code')
            payment_data['bank'] = 'MANDIRI'
            
        elif payment_method in ['gopay', 'qris']:
            actions = charge_response.get('actions', [])
            for a in actions:
                if a.get('name') == 'generate-qr-code':
                    payment_data['qr_code_url'] = a.get('url')
            payment_data['bank'] = None  # GoPay/QRIS gak pake bank

        return jsonify({'status': 'success', 'payment_data': payment_data, 'cart_ids': cart_ids})

    except Exception as e:
        db.session.rollback()
        import traceback
        traceback.print_exc()
        return jsonify({'status': 'error', 'message': f'Gagal Checkout: {str(e)}'}), 500
        
# =====================
# API: CLEAR CART (SETELAH BAYAR)
# =====================
@app.route('/api/cart/clear', methods=['POST'])
@login_required
def clear_cart():
    """
    Hapus item dari keranjang setelah pembayaran sukses
    
    Body JSON:
        {
            "item_ids": [1, 2, 3, ...]
        }
    
    Returns:
        JSON status success/error
    """
    data = request.get_json()
    item_ids = data.get('item_ids', [])
    
    if not item_ids:
        return jsonify({
            "status": "error",
            "message": "Tidak ada item yang akan dihapus"
        }), 400
    
    # Hapus item yang sudah dibayar
    deleted_count = Cart.query.filter(
        Cart.id.in_(item_ids), 
        Cart.user_id == current_user.id
    ).delete(synchronize_session=False)
    
    db.session.commit()
    
    return jsonify({
        "status": "success",
        "message": f"{deleted_count} item berhasil dihapus dari keranjang"
    })


# =====================
# ADD TO CART - WITH FULL DEBUG
# =====================
@app.route('/add-to-cart/<int:product_id>')
@login_required
def add_to_cart(product_id):
    """Add product to cart with variant info"""
    try:
        print("\n" + "="*60)
        print("ADD TO CART REQUEST")
        print("="*60)
        print(f"Product ID: {product_id}")
        print(f"User: {current_user.username} (ID: {current_user.id})")
        print(f"Request Args: {dict(request.args)}")
        
        # Get product
        product = Product.query.get_or_404(product_id)
        print(f"Product: {product.name}")
        
        # Validate ownership
        if product.seller_id == current_user.id:
            print("ERROR: Own product")
            return jsonify({
                "status": "error",
                "message": "Tidak bisa membeli produk sendiri"
            }), 400
        
        # Validate active
        if not product.is_active:
            print("ERROR: Product not active")
            return jsonify({
                "status": "error",
                "message": "Produk tidak tersedia"
            }), 400
        
        # Get parameters
        qty = request.args.get('qty', 1, type=int)
        variant_id = request.args.get('variant_id', type=int)
        
        print(f"Quantity: {qty}")
        print(f"Variant ID: {variant_id}")
        
        # Validate quantity
        if qty < 1:
            qty = 1
        elif qty > 99:
            qty = 99
        
        # Validate variant_id
        if not variant_id:
            print("ERROR: variant_id missing")
            return jsonify({
                "status": "error",
                "message": "Pilih warna dan storage terlebih dahulu"
            }), 400
        
        # Get variant
        variant = ProductVariant.query.get(variant_id)
        if not variant:
            print(f"ERROR: Variant {variant_id} not found")
            return jsonify({
                "status": "error",
                "message": "Varian tidak ditemukan"
            }), 404
        
        print(f"Variant: {variant.color_name} - {variant.storage}")
        print(f"Stock: {variant.stock}")
        print(f"Price: {variant.price}")
        
        # Validate variant belongs to product
        if variant.product_id != product_id:
            print(f"ERROR: Variant mismatch (variant.product_id={variant.product_id})")
            return jsonify({
                "status": "error",
                "message": "Varian tidak valid"
            }), 400
        
        # Validate variant active
        if not variant.is_active:
            print("ERROR: Variant not active")
            return jsonify({
                "status": "error",
                "message": "Varian tidak tersedia"
            }), 400
        
        # Validate stock
        if variant.stock < qty:
            print(f"ERROR: Insufficient stock (need {qty}, have {variant.stock})")
            return jsonify({
                "status": "error",
                "message": f"Stok {variant.color_name} {variant.storage} hanya {variant.stock}"
            }), 400
        
        # Check existing cart item
        existing_item = Cart.query.filter_by(
            user_id=current_user.id,
            product_id=product_id,
            variant_id=variant_id
        ).first()
        
        if existing_item:
            print(f"Existing item found (ID: {existing_item.id})")
            new_qty = existing_item.quantity + qty
            print(f"Current qty: {existing_item.quantity}, adding: {qty}, new: {new_qty}")
            
            if new_qty > variant.stock:
                print(f"ERROR: Total exceeds stock ({new_qty} > {variant.stock})")
                return jsonify({
                    "status": "error",
                    "message": f"Total quantity melebihi stok ({variant.stock})"
                }), 400
            
            existing_item.quantity = new_qty
            db.session.commit()
            
            print("SUCCESS: Updated existing item")
            print("="*60 + "\n")
            
            return jsonify({
                "status": "success",
                "message": f"{product.name} ({variant.color_name}, {variant.storage}) x{new_qty} berhasil diperbarui"
            })
        
        else:
            print("Creating new cart item")
            new_item = Cart(
                user_id=current_user.id,
                product_id=product_id,
                variant_id=variant_id,
                quantity=qty
            )
            
            db.session.add(new_item)
            db.session.commit()
            
            print(f"SUCCESS: Created new item (ID: {new_item.id})")
            print("="*60 + "\n")
            
            return jsonify({
                "status": "success",
                "message": f"{product.name} ({variant.color_name}, {variant.storage}) x{qty} ditambahkan ke keranjang"
            })
    
    except Exception as e:
        db.session.rollback()
        print(f"EXCEPTION: {str(e)}")
        import traceback
        traceback.print_exc()
        print("="*60 + "\n")
        
        return jsonify({
            "status": "error",
            "message": f"Server error: {str(e)}"
        }), 500

# =====================================================
# MIDTRANS CALLBACK - UPDATE STOCK SAAT PEMBAYARAN BERHASIL
# =====================================================
@app.route('/api/midtrans-callback', methods=['POST'])
def midtrans_callback():
    """
    Webhook dari Midtrans saat status pembayaran berubah.
    HANYA DI SINI stok berkurang!
    """
    response = make_response(jsonify({"status": "ok"}))
    response.headers.add("ngrok-skip-browser-warning", "true")

    try:
        data = request.get_json(silent=True)
        if not data:
            return response, 200

        order_id_midtrans = data.get('order_id')  # Contoh: INV-97D30B
        status_transaksi = data.get('transaction_status')

        print("\n" + "="*60)
        print("MIDTRANS CALLBACK RECEIVED")
        print("="*60)
        print(f"Order ID: {order_id_midtrans}")
        print(f"Transaction Status: {status_transaksi}")

        # Hanya proses jika pembayaran BERHASIL
        if status_transaksi in ['capture', 'settlement']:
            # Cari semua order dengan prefix ID ini
            orders = Order.query.filter(
                Order.order_id.like(f"{order_id_midtrans}%")
            ).all()
            
            if orders:
                print(f"Found {len(orders)} order(s) to process")
                
                for order in orders:
                    # Update status order
                    order.status = 'paid'
                    
                    # ✅ KURANGI STOK (INI SATU-SATUNYA TEMPAT!)
                    if order.variant_id:
                        success = update_stock_and_check_archive(
                            order.variant_id, 
                            order.quantity
                        )
                        if success:
                            print(f"Order {order.order_id}: Stock updated successfully")
                        else:
                            print(f"Order {order.order_id}: Failed to update stock")
                    else:
                        print(f"Order {order.order_id}: No variant_id (old data)")
                
                db.session.commit()
                print("SUCCESS: All orders paid & stock updated")
                print("="*60 + "\n")
            else:
                print("WARNING: No orders found")
                print("="*60 + "\n")
        else:
            print(f"INFO: Status '{status_transaksi}' - no action needed")
            print("="*60 + "\n")

    except Exception as e:
        db.session.rollback()
        print(f"ERROR in callback: {str(e)}")
        import traceback
        traceback.print_exc()
        print("="*60 + "\n")

    return response, 200

# =====================================================
# SELLER - RIWAYAT PENJUALAN (ORDER HISTORY)
# =====================================================
@app.route('/seller/sales-history')
@login_required
def seller_sales_history():
    """
    Halaman riwayat penjualan untuk seller.
    Menampilkan semua pesanan yang sudah dibayar (paid).
    """
    try:
        # Validasi role seller
        if current_user.role != 'penjual' or current_user.seller_status != 'approved':
            flash('Anda belum jadi penjual resmi!', 'warning')
            return redirect(url_for('profile'))
        
        # ✅ TAMBAHKAN IMPORT INI DI ATAS FUNGSI
        from sqlalchemy.orm import joinedload
        
        # ✅ GUNAKAN joinedload UNTUK LOAD RELASI buyer, product, variant
        # Ini yang bikin order.buyer bisa dipanggil tanpa error!
        sales = Order.query.options(
            joinedload(Order.buyer),      # ← Load data pembeli
            joinedload(Order.product),    # ← Load data produk
            joinedload(Order.variant)     # ← Load data varian
        ).filter_by(
            seller_id=current_user.id,
            status='paid'
        ).order_by(Order.created_at.desc()).all()
        
        # ✅ TAMBAHKAN DEBUG LOG (OPSIONAL, BISA DIHAPUS NANTI)
        print(f"\n{'='*60}")
        print(f"SALES HISTORY - Total found: {len(sales)}")
        if sales:
            print(f"Sample: {sales[0].buyer.username if sales[0].buyer else 'N/A'}")
        print(f"{'='*60}\n")
        
        # Hitung total pendapatan & total unit terjual
        total_revenue = sum(order.total_price for order in sales)
        total_units = sum(order.quantity for order in sales)
        
        # Group by tanggal untuk statistik
        from collections import defaultdict
        daily_stats = defaultdict(lambda: {'revenue': 0, 'units': 0})
        
        for order in sales:
            date_key = order.created_at.strftime('%Y-%m-%d')
            daily_stats[date_key]['revenue'] += order.total_price
            daily_stats[date_key]['units'] += order.quantity
        
        return render_template('seller/sales_history.html',
                              sales=sales,
                              total_revenue=total_revenue,
                              total_units=total_units,
                              daily_stats=dict(daily_stats))
    
    # ✅ TAMBAHKAN ERROR HANDLING
    except Exception as e:
        print(f"\nERROR IN SALES HISTORY: {str(e)}\n")
        import traceback
        traceback.print_exc()
        
        flash(f'Terjadi kesalahan: {str(e)}', 'danger')
        return redirect(url_for('seller_dashboard'))

# ==========================================
# SELLER - MONITOR KERANJANG & BROADCAST
# ==========================================

@app.route('/seller/cart-monitor')
@login_required
def seller_cart_monitor():
    """Menampilkan siapa saja yang menyimpan produk seller di keranjang mereka"""
    try:
        # 1. Ambil data keranjang yang berisi produk milik seller ini
        from sqlalchemy.orm import joinedload
        
        cart_items = Cart.query.join(Product).filter(
            Product.seller_id == current_user.id
        ).options(
            joinedload(Cart.product),
            joinedload(Cart.variant),
            joinedload(Cart.user)
        ).all()

        # 2. Kelompokkan data berdasarkan pembeli (Satu kotak satu orang)
        buyers_dict = {}
        for item in cart_items:
            buyer = item.user
            if buyer.id not in buyers_dict:
                buyers_dict[buyer.id] = {
                    'username': buyer.username,
                    'total_items': 0,
                    'cart_items': []
                }
            
            # Masukkan detail produk ke dalam list keranjang si pembeli
            buyers_dict[buyer.id]['cart_items'].append({
                'product_name': item.product.name,
                'product_image': item.product.image,
                'color_name': item.variant.color_name if item.variant else "N/A",
                'color_code': item.variant.color_code if item.variant else "#cccccc",
                'storage': item.variant.storage if item.variant else "-",
                'quantity': item.quantity,
                'added_at': datetime.now() # Fallback waktu
            })
            buyers_dict[buyer.id]['total_items'] += 1

        return render_template('seller/cart_monitor.html', potential_buyers=buyers_dict.values())

    except Exception as e:
        print(f"ERROR MONITOR KERANJANG: {e}")
        return f"Terjadi kesalahan pada database: {str(e)}"


@app.route('/seller/send-broadcast', methods=['POST'])
@login_required
def send_broadcast():
    """Logika untuk memproses pengiriman pesan promo massal + DISTRIBUSI VOUCHER"""
    try:
        from models.voucher import Voucher, UserVoucher
        
        # 1. Ambil data dari form
        target_group = request.form.get('target') 
        voucher_code = request.form.get('voucher_code')  # ← BARU! Ambil kode voucher
        message_content = request.form.get('message')

        # Validasi
        if not message_content:
            flash("Pesan tidak boleh kosong, Puh!", "danger")
            return redirect(url_for('seller_broadcast'))
        
        if not voucher_code:
            flash("Pilih voucher dulu sebelum broadcast!", "warning")
            return redirect(url_for('seller_broadcast'))

        # 2. Cari data voucher yang mau disebarkan
        voucher = Voucher.query.filter_by(
            code=voucher_code.upper().strip(),
            seller_id=current_user.id,
            is_active=True
        ).first()
        
        if not voucher:
            flash("Voucher tidak ditemukan atau sudah dimatikan!", "danger")
            return redirect(url_for('seller_broadcast'))

        # 3. Tentukan target penerima
        target_users = []
        
        if target_group == 'followers':
            # Ambil semua follower toko ini
            followers = Follow.query.filter_by(seller_id=current_user.id).all()
            target_users = [f.follower_id for f in followers]
        
        elif target_group == 'cart_users':
            # Ambil user yang punya produk seller ini di keranjang
            from sqlalchemy import distinct
            cart_users = db.session.query(distinct(Cart.user_id)).join(Product).filter(
                Product.seller_id == current_user.id
            ).all()
            target_users = [u[0] for u in cart_users]
        
        if not target_users:
            flash(f"Tidak ada {target_group} yang ditemukan!", "warning")
            return redirect(url_for('seller_broadcast'))

        # 4. DISTRIBUSIKAN VOUCHER KE DOMPET SETIAP USER
        success_count = 0
        for user_id in target_users:
            # Cek apakah user sudah punya voucher ini di dompet (max 5 lembar)
            existing_count = UserVoucher.query.filter_by(
                user_id=user_id,
                voucher_id=voucher.id,
                is_used=False
            ).count()
            
            if existing_count < 5:  # Batas maksimal 5 lembar per user
                new_claim = UserVoucher(
                    user_id=user_id,
                    voucher_id=voucher.id
                )
                db.session.add(new_claim)
                success_count += 1

        # 5. Simpan catatan broadcast
        new_broadcast = BroadcastMessage(
            seller_id=current_user.id,
            content=message_content,
            target_group=target_group
        )
        db.session.add(new_broadcast)
        
        db.session.commit()

        flash(f"✅ Voucher berhasil dikirim ke {success_count} orang dari grup: {target_group}!", "success")
        return redirect(url_for('seller_dashboard'))

    except Exception as e:
        db.session.rollback()
        print(f"ERROR BROADCAST: {e}")
        import traceback
        traceback.print_exc()
        flash(f"Gagal mengirim voucher: {str(e)}", "danger")
        return redirect(url_for('seller_broadcast'))

@app.route('/seller/voucher/add', methods=['GET', 'POST'])
@login_required
def seller_add_voucher():
    if current_user.role != 'penjual':
        flash('Hanya penjual yang bisa bikin voucher, Puh!', 'danger')
        return redirect(url_for('home'))

    if request.method == 'POST':
        try:
            code = request.form.get('code').upper().strip()
            discount = int(request.form.get('discount'))
            budget = int(request.form.get('budget'))
            quota = int(request.form.get('quota'))
            min_purchase = int(request.form.get('min_purchase', 0))
            expired_at = datetime.strptime(request.form.get('expired_at'), '%Y-%m-%d')

            existing = Voucher.query.filter_by(code=code).first()
            if existing:
                flash('Kode voucher sudah ada, cari yang unik Puh!', 'warning')
                return redirect(url_for('seller_add_voucher'))

            # ✅ UBAH DI SINI: Tambahkan is_active=False
            new_v = Voucher(
                seller_id=current_user.id,
                code=code,
                discount_value=discount,
                total_budget=budget,
                quota=quota,
                min_purchase=min_purchase,
                expired_at=expired_at,
                is_active=False # <--- Ini kuncinya biar gak langsung nongol di toko
            )
            
            db.session.add(new_v)
            db.session.commit()
            
            # ✅ UBAH DI SINI: Pesan sukses lebih informatif & redirect ke broadcast
            flash(f'Voucher {code} berhasil dibuat! Aktifkan di menu Broadcast untuk menyiarkan.', 'success')
            return redirect(url_for('seller_broadcast')) 
            
        except Exception as e:
            db.session.rollback()
            flash(f'Error: {str(e)}', 'danger')

    # Ambil tanggal hari ini untuk membatasi input kalender di HTML (opsional)
    now_date = datetime.now().strftime('%Y-%m-%d')
    return render_template('seller/add_voucher.html', now_date=now_date)

@app.route('/seller/broadcast')
@login_required
def seller_broadcast():
    if current_user.role != 'penjual':
        return redirect(url_for('home'))
        
    # Ambil koleksi voucher milik seller (baik yang ON maupun OFF)
    my_vouchers = Voucher.query.filter_by(
        seller_id=current_user.id
    ).order_by(Voucher.created_at.desc()).all()
    
    # Ambil produk jika Sepuh butuh buat list di halaman yang sama
    my_products = Product.query.filter_by(seller_id=current_user.id).all()
    
    return render_template('seller/broadcast.html', 
                           vouchers=my_vouchers, 
                           products=my_products)

@app.route('/api/voucher/toggle/<int:id>', methods=['POST'])
@login_required
def toggle_voucher(id):
    """API saklar buat nyalain/matiin voucher di toko tanpa refresh halaman"""
    v = Voucher.query.get_or_404(id)
    
    # Keamanan: Cek apakah ini voucher milik seller yang login
    if v.seller_id != current_user.id:
        return jsonify({"status": "error", "message": "Bukan voucher kamu, Puh!"}), 403
    
    # Balikkan status (True jadi False, False jadi True)
    v.is_active = not v.is_active
    db.session.commit()
    
    status_text = "LIVE (Aktif)" if v.is_active else "OFF (Nonaktif)"
    return jsonify({
        "status": "success", 
        "is_active": v.is_active, 
        "message": f"Voucher {v.code} sekarang {status_text}"
    })
# --- ROUTE HAPUS VOUCHER ---
@app.route('/seller/voucher/delete/<int:id>')
@login_required
def delete_voucher(id):
    v = Voucher.query.get_or_404(id)
    if v.seller_id == current_user.id:
        db.session.delete(v)
        db.session.commit()
        flash('Voucher berhasil dihapus permanen!', 'success')
    return redirect(url_for('seller_broadcast'))


# =====================================================
# ROUTE: PENGATURAN PRIVASI
# =====================================================
@app.route('/privacy-settings')
@login_required
def privacy_settings():
    """Halaman pengaturan privasi user"""
    return render_template('privacy_settings.html', user=current_user)


# =====================================================
# API: REQUEST DELETE ACCOUNT (USER)
# =====================================================
@app.route('/request-delete-account', methods=['POST'])
@login_required
def request_delete_account():
    """
    User mengajukan permintaan hapus akun.
    Admin yang akan review & approve.
    """
    try:
        data = request.get_json()
        
        if not data.get('confirm'):
            return jsonify({
                "status": "error",
                "message": "Konfirmasi tidak valid"
            }), 400
        
        # Cek apakah sudah pernah request sebelumnya
        if current_user.deletion_requested_at:
            return jsonify({
                "status": "warning",
                "message": "Anda sudah mengajukan permintaan sebelumnya. Tunggu admin review ya!"
            })
        
        # Flag akun untuk review admin
        current_user.deletion_requested_at = datetime.now()
        current_user.deletion_reason = data.get('reason', 'User request')
        db.session.commit()
        
        return jsonify({
            "status": "success",
            "message": "Permintaan penghapusan akun berhasil dikirim ke admin"
        })
    
    except Exception as e:
        db.session.rollback()
        return jsonify({
            "status": "error",
            "message": f"Terjadi kesalahan: {str(e)}"
        }), 500


# =====================================================
# ADMIN: DAFTAR PERMINTAAN HAPUS AKUN
# =====================================================
@app.route('/admin/delete-requests')
@login_required
def admin_delete_requests():
    """Halaman admin untuk review permintaan hapus akun"""
    if current_user.role != 'admin':
        return "Akses ditolak", 403
    
    # Ambil semua user yang minta hapus akun
    delete_requests = User.query.filter(
        User.deletion_requested_at.isnot(None)
    ).order_by(User.deletion_requested_at.desc()).all()
    
    return render_template('admin/delete_requests.html', requests=delete_requests)


# =====================================================
# ADMIN: APPROVE HAPUS AKUN (EKSEKUSI PENGHAPUSAN)
# =====================================================
@app.route('/admin/approve-delete/<int:user_id>')
@login_required
def admin_approve_delete(user_id):
    """Admin menyetujui & menghapus akun user PERMANEN"""
    if current_user.role != 'admin':
        return "Akses ditolak", 403
    
    user = User.query.get_or_404(user_id)
    
    # Proteksi: Jangan hapus akun admin
    if user.role == 'admin':
        flash("Tidak bisa menghapus akun admin!", "danger")
        return redirect(url_for('admin_delete_requests'))
    
    # Proteksi: Jangan hapus diri sendiri
    if user.id == current_user.id:
        flash("Tidak bisa menghapus akun sendiri!", "danger")
        return redirect(url_for('admin_delete_requests'))
    
    try:
        username = user.username
        
        # HAPUS DATA TERKAIT DULU (CASCADE DELETE)
        # 1. Hapus produk penjual
        Product.query.filter_by(seller_id=user.id).delete()
        
        # 2. Hapus keranjang
        Cart.query.filter_by(user_id=user.id).delete()
        
        # 3. Hapus order
        Order.query.filter_by(user_id=user.id).delete()
        
        # 4. Hapus follow
        Follow.query.filter_by(follower_id=user.id).delete()
        Follow.query.filter_by(seller_id=user.id).delete()
        
        # 5. Hapus broadcast message
        BroadcastMessage.query.filter_by(seller_id=user.id).delete()
        
        # 6. TERAKHIR: Hapus user
        db.session.delete(user)
        db.session.commit()
        
        flash(f"Akun {username} berhasil dihapus secara permanen!", "success")
    
    except Exception as e:
        db.session.rollback()
        flash(f"Gagal menghapus akun: {str(e)}", "danger")
    
    return redirect(url_for('admin_delete_requests'))


# =====================================================
# ADMIN: REJECT HAPUS AKUN (BATALKAN PERMINTAAN)
# =====================================================
@app.route('/admin/reject-delete/<int:user_id>')
@login_required
def admin_reject_delete(user_id):
    """Admin menolak permintaan hapus akun"""
    if current_user.role != 'admin':
        return "Akses ditolak", 403
    
    user = User.query.get_or_404(user_id)
    
    # Reset flag
    user.deletion_requested_at = None
    user.deletion_reason = None
    db.session.commit()
    
    flash(f"Permintaan hapus akun {user.username} ditolak. User bisa menggunakan akun kembali.", "info")
    return redirect(url_for('admin_delete_requests'))

# =====================================================
# USER - RIWAYAT PESANAN (PEMBELI)
# =====================================================
@app.route('/user/orders')
@login_required
def user_orders():
    from sqlalchemy.orm import joinedload
    from models.product import Review
    
    orders = Order.query.options(
        joinedload(Order.buyer),
        joinedload(Order.product),
        joinedload(Order.variant)
    ).filter_by(
        user_id=current_user.id
    ).order_by(Order.created_at.desc()).all()
    
    orders_list = []
    total_paid = 0
    total_pending = 0
    total_spent = 0
    
    for o in orders:
        if o.product is None:
            continue
        
        # ✅ HITUNG HARGA FINAL (DENGAN DISKON)
        final_price = o.total_price + (o.shipping_fee or 0) + (o.tax_amount or 0) - (o.discount_amount or 0)
        
        if o.status == 'paid':
            total_paid += 1
            total_spent += final_price  # ✅ PAKAI HARGA FINAL
        elif o.status == 'pending':
            total_pending += 1
        
        has_review = Review.query.filter_by(order_id=o.order_id).first() is not None
        
        orders_list.append({
            'order_id': o.order_id,
            'product_id': o.product_id,
            'snap_token': o.snap_token,
            'product_name': o.product.name,
            'product_image': o.product.image,
            'variant_color': o.variant.color_name if o.variant else None,
            'variant_storage': o.variant.storage if o.variant else None,
            'quantity': o.quantity,
            'total_price': final_price,  # ✅ GANTI JADI FINAL PRICE
            'discount': o.discount_amount or 0,  # ✅ TAMBAHIN INFO DISKON
            'voucher_code': o.voucher_code,  # ✅ TAMBAHIN KODE VOUCHER
            'status': o.status,
            'seller_name': o.seller.username if o.seller else "Toko Tidak Ditemukan",
            'created_at': o.created_at.strftime('%d %b %Y, %H:%M'),
            'has_review': has_review
        })
    
    return jsonify({
        'status': 'success',
        'total_orders': len(orders_list),
        'total_paid': total_paid,
        'total_pending': total_pending,
        'total_spent': total_spent,
        'orders': orders_list
    })

# =====================================================
# API: SUBMIT REVIEW PRODUK
# =====================================================
@app.route('/api/review/submit', methods=['POST'])
@login_required
def submit_review():
    """Menyimpan ulasan produk dari pembeli yang sudah bayar"""
    from models.product import Review # Pastikan import ini ada jika beda file
    
    try:
        data = request.get_json()
        order_id = data.get('order_id')
        rating = data.get('rating')
        comment = data.get('comment')

        # 1. Validasi: Cari order-nya
        order = Order.query.filter_by(order_id=order_id, user_id=current_user.id).first()
        
        if not order:
            return jsonify({"status": "error", "message": "Pesanan tidak ditemukan!"}), 404
        
        if order.status != 'paid':
            return jsonify({"status": "error", "message": "Selesaikan pembayaran dulu baru bisa kasih ulasan, Puh!"}), 403

        # 2. Cek apakah sudah pernah review order ini? (Cegah spam)
        existing_review = Review.query.filter_by(order_id=order_id).first()
        if existing_review:
            return jsonify({"status": "error", "message": "Kamu sudah kasih ulasan buat pesanan ini."}), 400

        # 3. Simpan Review
        new_review = Review(
            user_id=current_user.id,
            product_id=order.product_id,
            order_id=order_id,
            rating=int(rating),
            comment=comment
        )
        
        db.session.add(new_review)
        db.session.commit()

        return jsonify({"status": "success", "message": "Ulasan berhasil disimpan! Makasih ya Puh. ⭐"})

    except Exception as e:
        db.session.rollback()
        print(f"ERROR SUBMIT REVIEW: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500

# =====================================================
# API: GET REVIEW BY ORDER ID (UNTUK TAMPILKAN REVIEW)
# =====================================================
@app.route('/api/review/get/<order_id>')
@login_required
def get_review(order_id):
    """Mengambil review yang sudah ditulis user untuk order tertentu"""
    from models.product import Review
    
    try:
        # Cari review berdasarkan order_id dan user_id (proteksi)
        review = Review.query.filter_by(
            order_id=order_id,
            user_id=current_user.id
        ).first()
        
        if not review:
            return jsonify({
                "status": "error",
                "message": "Review tidak ditemukan"
            }), 404
        
        # Ambil nama produk dari relasi
        product_name = review.product.name if review.product else "Produk Tidak Ditemukan"
        
        return jsonify({
            "status": "success",
            "review": {
                "order_id": review.order_id,
                "product_name": product_name,
                "rating": review.rating,
                "comment": review.comment,
                "created_at": review.created_at.strftime('%d %b %Y, %H:%M')
            }
        })
    
    except Exception as e:
        print(f"ERROR GET REVIEW: {e}")
        return jsonify({
            "status": "error",
            "message": str(e)
        }), 500

# =====================================================
# ROUTE: PAYMENT INSTRUCTION PAGE
# =====================================================
@app.route('/payment-instruction')
@login_required
def payment_instruction():
    """
    Halaman instruksi pembayaran dengan VA/QR code.
    Data payment dikirim via query string.
    """
    import json
    from urllib.parse import unquote
    
    # Ambil data dari query string
    payment_data_str = request.args.get('data', '')
    
    # ✅ DEBUG: Print data mentah
    print("\n" + "="*60)
    print("PAYMENT INSTRUCTION - RAW DATA:")
    print(payment_data_str)
    print("="*60 + "\n")
    
    if not payment_data_str:
        flash('Data pembayaran tidak ditemukan', 'danger')
        return redirect(url_for('view_cart'))
    
    try:
        # ✅ PERBAIKAN: Decode dulu baru parse JSON
        decoded_data = unquote(payment_data_str)
        payment_data = json.loads(decoded_data)
        
        # ✅ DEBUG: Print data setelah parse
        print("PARSED PAYMENT DATA:")
        print(payment_data)
        print("="*60 + "\n")
        
        return render_template('payment_instruction.html', 
                              payment_data=payment_data)
    
    except json.JSONDecodeError as e:
        print(f"JSON DECODE ERROR: {str(e)}")
        print(f"Failed data: {payment_data_str}")
        flash('Data pembayaran tidak valid (JSON Error)', 'danger')
        return redirect(url_for('view_cart'))
    
    except Exception as e:
        print(f"GENERAL ERROR: {str(e)}")
        import traceback
        traceback.print_exc()
        flash(f'Terjadi kesalahan: {str(e)}', 'danger')
        return redirect(url_for('view_cart'))

# =====================================================
# API: CHECK PAYMENT STATUS
# =====================================================
@app.route('/api/payment/check-status', methods=['POST'])
@login_required
def check_payment_status():
    """
    Cek status pembayaran dari Midtrans.
    Dipanggil otomatis tiap 30 detik dari frontend.
    """
    try:
        data = request.get_json()
        order_id = data.get('order_id')
        
        if not order_id:
            return jsonify({
                'status': 'error',
                'message': 'Order ID tidak ditemukan'
            }), 400
        
        # Panggil Midtrans Status API
        status_response = core_api.transactions.status(order_id)
        
        transaction_status = status_response.get('transaction_status')
        
        # Update status di database jika sudah paid
        if transaction_status in ['capture', 'settlement']:
            orders = Order.query.filter(
                Order.order_id.like(f"{order_id}%")
            ).all()
            
            for order in orders:
                if order.status != 'paid':
                    order.status = 'paid'
                    
                    # Update stock
                    if order.variant_id:
                        update_stock_and_check_archive(
                            order.variant_id,
                            order.quantity
                        )
            
            db.session.commit()
            
            return jsonify({
                'status': 'paid',
                'message': 'Pembayaran berhasil!'
            })
        
        elif transaction_status == 'pending':
            return jsonify({
                'status': 'pending',
                'message': 'Menunggu pembayaran'
            })
        
        elif transaction_status in ['deny', 'cancel', 'expire']:
            return jsonify({
                'status': 'failed',
                'message': 'Pembayaran gagal atau expired'
            })
        
        else:
            return jsonify({
                'status': 'unknown',
                'message': f'Status: {transaction_status}'
            })
    
    except Exception as e:
        print(f"ERROR CHECK STATUS: {str(e)}")
        import traceback
        traceback.print_exc()
        
        return jsonify({
            'status': 'error',
            'message': f'Gagal cek status: {str(e)}'
        }), 500

@app.route('/api/payment/cancel', methods=['POST'])
@login_required
def cancel_payment():
    data = request.get_json()
    order_id = data.get('order_id')
    
    # 1. Cari data order yang mau dibatalkan
    orders = Order.query.filter(Order.order_id.like(f"{order_id}%")).all()
    
    if orders:
        for order in orders:
            # 2. Masukkan kembali barang ke tabel Cart sebelum Order dihapus/di-cancel
            # Biar user pas balik ke halaman Checkout/Cart barangnya gak hilang
            existing_cart = Cart.query.filter_by(
                user_id=current_user.id, 
                product_id=order.product_id,
                variant_id=order.variant_id
            ).first()
            
            if not existing_cart:
                new_cart = Cart(
                    user_id=current_user.id,
                    product_id=order.product_id,
                    variant_id=order.variant_id,
                    quantity=order.quantity
                )
                db.session.add(new_cart)
            
            order.status = 'cancelled'
        
        db.session.commit()
        return jsonify({'status': 'success'})
    
    return jsonify({'status': 'error'}), 400

@app.route('/api/payment/get-instruction/<order_id>')
@login_required
def get_payment_instruction(order_id):
    try:
        # 1. Cari data order (pakai .first() agar tidak error)
        order = Order.query.filter_by(order_id=order_id, user_id=current_user.id).first()
        
        if not order:
            return jsonify({'status': 'error', 'message': 'Pesanan tidak ditemukan'}), 404

        # 2. Ambil ID Invoice Utama (Tanpa akhiran -1, -2 dst)
        # Misal: INV-D34FE196-1 jadi INV-D34FE196
        main_invoice = order.order_id.split('-')[0] + "-" + order.order_id.split('-')[1]

        # 3. Panggil status ke Midtrans (Gunakan .transactions.status)
        try:
            status_midtrans = core_api.transactions.status(main_invoice)
        except Exception as midtrans_err:
            print(f"Midtrans API Error: {str(midtrans_err)}")
            return jsonify({'status': 'error', 'message': 'Gagal cek status ke Midtrans'}), 500

        # 4. Siapkan data untuk dikirim ke halaman instruksi
        payment_data = {
            'order_id': main_invoice,
            'payment_method': order.payment_method,
            'total_amount': order.total_price, # Bisa pakai status_midtrans.get('gross_amount')
        }
        
        # 5. Ambil VA atau Bill Key tergantung banknya
        if 'va_numbers' in status_midtrans:
            payment_data['va_number'] = status_midtrans['va_numbers'][0]['va_number']
            payment_data['bank'] = status_midtrans['va_numbers'][0]['bank']
        elif 'bill_key' in status_midtrans:
            payment_data['bill_key'] = status_midtrans.get('bill_key')
            payment_data['biller_code'] = status_midtrans.get('biller_code')
        elif 'permata_va_number' in status_midtrans:
            payment_data['va_number'] = status_midtrans.get('permata_va_number')
            payment_data['bank'] = 'permata'

        return jsonify({'status': 'success', 'payment_data': payment_data})

    except Exception as e:
        print(f"GENERAL ERROR: {str(e)}") # Liat errornya di terminal Flask lu
        return jsonify({'status': 'error', 'message': str(e)}), 500


# 1. GET ALL ADDRESSES (List semua alamat user)
@app.route('/api/address/get', methods=['GET'])
@login_required
def get_all_addresses():
    try:
        addresses = Address.query.filter_by(user_id=current_user.id).order_by(
            Address.is_default.desc(),
            Address.created_at.desc()
        ).all()
        
        addresses_list = []
        for addr in addresses:
            addresses_list.append({
                'id': addr.id,
                'label': addr.label,
                'recipient_name': addr.recipient_name,
                'phone': addr.phone,
                'full_address': addr.full_address,
                'city': addr.city,
                'postal_code': addr.postal_code,
                'is_default': addr.is_default,
                'created_at': addr.created_at.strftime('%d %b %Y')
            })
        
        return jsonify({
            'status': 'success',
            'addresses': addresses_list,
            'total': len(addresses_list)
        })
    
    except Exception as e:
        return jsonify({
            'status': 'error',
            'message': f'Gagal memuat alamat: {str(e)}'
        }), 500


# 2. ADD NEW ADDRESS
@app.route('/api/address/add', methods=['POST'])
@login_required
def add_address():
    try:
        data = request.get_json()
        
        # Validasi input
        required_fields = ['label', 'recipient_name', 'phone', 'full_address', 'city']
        for field in required_fields:
            if not data.get(field):
                return jsonify({
                    'status': 'error',
                    'message': f'Field {field} wajib diisi'
                }), 400
        
        is_default = data.get('is_default', False)
        
        # Cek apakah user sudah punya alamat
        existing_count = Address.query.filter_by(user_id=current_user.id).count()
        
        # Jika ini alamat pertama, otomatis jadi default
        if existing_count == 0:
            is_default = True
        
        # Jika di-set sebagai default, unset alamat default lainnya
        if is_default:
            Address.query.filter_by(
                user_id=current_user.id, 
                is_default=True
            ).update({'is_default': False})
        
        # Buat alamat baru
        new_address = Address(
            user_id=current_user.id,
            label=data['label'],
            recipient_name=data['recipient_name'],
            phone=data['phone'],
            full_address=data['full_address'],
            city=data['city'],
            postal_code=data.get('postal_code', ''),
            is_default=is_default
        )
        
        db.session.add(new_address)
        db.session.commit()
        
        return jsonify({
            'status': 'success',
            'message': 'Alamat berhasil ditambahkan',
            'address_id': new_address.id
        })
    
    except Exception as e:
        db.session.rollback()
        return jsonify({
            'status': 'error',
            'message': f'Gagal menambahkan alamat: {str(e)}'
        }), 500


# 3. UPDATE ADDRESS (Simplified - ID dalam body)
@app.route('/api/address/update', methods=['POST'])
@login_required
def update_address():
    try:
        data = request.get_json()
        
        # Ambil address_id dari body
        address_id = data.get('address_id')
        if not address_id:
            return jsonify({
                'status': 'error',
                'message': 'Address ID tidak ditemukan'
            }), 400
        
        # Cari alamat yang akan diupdate
        address = Address.query.filter_by(
            id=address_id, 
            user_id=current_user.id
        ).first()
        
        if not address:
            return jsonify({
                'status': 'error',
                'message': 'Alamat tidak ditemukan'
            }), 404
        
        # Update fields
        address.label = data.get('label', address.label)
        address.recipient_name = data.get('recipient_name', address.recipient_name)
        address.phone = data.get('phone', address.phone)
        address.full_address = data.get('full_address', address.full_address)
        address.city = data.get('city', address.city)
        address.postal_code = data.get('postal_code', address.postal_code)
        
        # Handle default status
        is_default = data.get('is_default', False)
        if is_default and not address.is_default:
            Address.query.filter_by(
                user_id=current_user.id, 
                is_default=True
            ).update({'is_default': False})
            address.is_default = True
        elif not is_default and address.is_default:
            address.is_default = False
            first_address = Address.query.filter_by(
                user_id=current_user.id
            ).filter(Address.id != address_id).first()
            if first_address:
                first_address.is_default = True
        
        address.updated_at = datetime.utcnow()
        db.session.commit()
        
        return jsonify({
            'status': 'success',
            'message': 'Alamat berhasil diperbarui'
        })
    
    except Exception as e:
        db.session.rollback()
        return jsonify({
            'status': 'error',
            'message': f'Gagal memperbarui alamat: {str(e)}'
        }), 500


# 4. DELETE ADDRESS (ID dalam body)
@app.route('/api/address/delete', methods=['POST'])
@login_required
def delete_address():
    try:
        data = request.get_json()
        address_id = data.get('address_id')
        
        if not address_id:
            return jsonify({
                'status': 'error',
                'message': 'Address ID tidak ditemukan'
            }), 400
        
        address = Address.query.filter_by(
            id=address_id, 
            user_id=current_user.id
        ).first()
        
        if not address:
            return jsonify({
                'status': 'error',
                'message': 'Alamat tidak ditemukan'
            }), 404
        
        was_default = address.is_default
        
        db.session.delete(address)
        db.session.commit()
        
        # Jika yang dihapus adalah alamat default, set alamat lain jadi default
        if was_default:
            first_address = Address.query.filter_by(
                user_id=current_user.id
            ).first()
            if first_address:
                first_address.is_default = True
                db.session.commit()
        
        return jsonify({
            'status': 'success',
            'message': 'Alamat berhasil dihapus'
        })
    
    except Exception as e:
        db.session.rollback()
        return jsonify({
            'status': 'error',
            'message': f'Gagal menghapus alamat: {str(e)}'
        }), 500


# 5. SET DEFAULT ADDRESS (ID dalam body)
@app.route('/api/address/set-default', methods=['POST'])
@login_required
def set_default_address():
    try:
        data = request.get_json()
        address_id = data.get('address_id')
        
        if not address_id:
            return jsonify({
                'status': 'error',
                'message': 'Address ID tidak ditemukan'
            }), 400
        
        # Cek apakah alamat ada dan milik user
        address = Address.query.filter_by(
            id=address_id, 
            user_id=current_user.id
        ).first()
        
        if not address:
            return jsonify({
                'status': 'error',
                'message': 'Alamat tidak ditemukan'
            }), 404
        
        # Unset semua alamat default user ini
        Address.query.filter_by(
            user_id=current_user.id, 
            is_default=True
        ).update({'is_default': False})
        
        # Set alamat ini sebagai default
        address.is_default = True
        address.updated_at = datetime.utcnow()
        
        db.session.commit()
        
        return jsonify({
            'status': 'success',
            'message': 'Alamat berhasil dijadikan alamat utama'
        })
    
    except Exception as e:
        db.session.rollback()
        return jsonify({
            'status': 'error',
            'message': f'Gagal mengubah alamat utama: {str(e)}'
        }), 500


# ===== HELPER FUNCTION =====
# Function untuk mendapatkan alamat default user (bisa dipanggil dari route lain)
def get_default_address(user_id):
    """Get user's default address"""
    return Address.query.filter_by(
        user_id=user_id, 
        is_default=True
    ).first()


# =====================================================
# COMPLETE ADDRESS MANAGEMENT ROUTES
# Tambahkan di app.py setelah route address yang ada
# =====================================================

@app.route('/api/address/get-for-checkout')
@login_required
def get_addresses_for_checkout():
    """
    API khusus untuk checkout - return alamat dengan format lebih detail
    """
    try:
        addresses = Address.query.filter_by(
            user_id=current_user.id
        ).order_by(
            Address.is_default.desc(),
            Address.created_at.desc()
        ).all()
        
        addresses_list = []
        for addr in addresses:
            addresses_list.append({
                'id': addr.id,
                'label': addr.label,
                'recipient_name': addr.recipient_name,
                'phone': addr.phone,
                'full_address': addr.full_address,
                'city': addr.city,
                'postal_code': addr.postal_code or '-',
                'is_default': addr.is_default,
                # Format untuk display
                'display_name': f"{addr.recipient_name} ({addr.label})",
                'display_address': f"{addr.full_address}, {addr.city}",
                'created_at': addr.created_at.strftime('%d %b %Y')
            })
        
        return jsonify({
            'status': 'success',
            'addresses': addresses_list,
            'total': len(addresses_list),
            'has_default': any(a['is_default'] for a in addresses_list)
        })
    
    except Exception as e:
        print(f"ERROR GET ADDRESSES FOR CHECKOUT: {str(e)}")
        return jsonify({
            'status': 'error',
            'message': f'Gagal memuat alamat: {str(e)}'
        }), 500


@app.route('/api/address/quick-add', methods=['POST'])
@login_required
def quick_add_address():
    """
    Quick add address dari halaman checkout
    Langsung return data alamat yang baru dibuat
    """
    try:
        data = request.get_json()
        
        # Validasi
        required = ['label', 'recipient_name', 'phone', 'full_address', 'city']
        for field in required:
            if not data.get(field):
                return jsonify({
                    'status': 'error',
                    'message': f'{field} wajib diisi'
                }), 400
        
        # Cek jumlah alamat user (max 10)
        count = Address.query.filter_by(user_id=current_user.id).count()
        if count >= 10:
            return jsonify({
                'status': 'error',
                'message': 'Maksimal 10 alamat tersimpan'
            }), 400
        
        is_default = data.get('is_default', False)
        
        # Auto set default jika ini alamat pertama
        if count == 0:
            is_default = True
        
        # Unset default lama jika ada
        if is_default:
            Address.query.filter_by(
                user_id=current_user.id,
                is_default=True
            ).update({'is_default': False})
        
        # Create new address
        new_addr = Address(
            user_id=current_user.id,
            label=data['label'],
            recipient_name=data['recipient_name'],
            phone=data['phone'],
            full_address=data['full_address'],
            city=data['city'],
            postal_code=data.get('postal_code', ''),
            is_default=is_default
        )
        
        db.session.add(new_addr)
        db.session.commit()
        
        # Return data alamat baru
        return jsonify({
            'status': 'success',
            'message': 'Alamat berhasil ditambahkan',
            'address': {
                'id': new_addr.id,
                'label': new_addr.label,
                'recipient_name': new_addr.recipient_name,
                'phone': new_addr.phone,
                'full_address': new_addr.full_address,
                'city': new_addr.city,
                'postal_code': new_addr.postal_code or '-',
                'is_default': new_addr.is_default,
                'display_name': f"{new_addr.recipient_name} ({new_addr.label})",
                'display_address': f"{new_addr.full_address}, {new_addr.city}"
            }
        })
    
    except Exception as e:
        db.session.rollback()
        print(f"ERROR QUICK ADD ADDRESS: {str(e)}")
        return jsonify({
            'status': 'error',
            'message': f'Gagal menambahkan alamat: {str(e)}'
        }), 500

@app.route('/api/voucher/check', methods=['POST'])
@login_required
def check_voucher():
    data = request.get_json()
    code = data.get('code').upper().strip()
    subtotal = data.get('subtotal')

    # 1. Cari voucher-nya
    v = Voucher.query.filter_by(code=code, is_active=True).first()
    if not v:
        return jsonify({'status': 'error', 'message': 'Voucher tidak valid!'})

    # 2. KUNCI UTAMA: Cek apakah user ini sudah pernah pakai voucher ini?
    # Kita cek di tabel Order, apakah ada order milik user ini dengan kode voucher tersebut
    # yang statusnya sudah dibayar (paid) atau sedang menunggu (pending)
    already_used = Order.query.filter(
        Order.user_id == current_user.id,
        Order.voucher_code == code,
        Order.status.in_(['pending', 'paid']) 
    ).first()

    if already_used:
        return jsonify({
            'status': 'error', 
            'message': 'Waduh Puh, voucher ini cuma bisa dipakai 1x per akun!'
        })

    # 3. Validasi budget & kuota (Biar gak jebol)
    if v.used_count >= v.quota or (v.total_budget - v.used_budget) < v.discount_value:
        return jsonify({'status': 'error', 'message': 'Kuota diskon toko sudah habis!'})

    return jsonify({
        'status': 'success',
        'discount_value': v.discount_value,
        'message': 'Voucher berhasil dipasang!'
    })

@app.route('/api/voucher/claim/<int:voucher_id>', methods=['POST'])
@login_required
def claim_voucher(voucher_id):
    from models.voucher import Voucher, UserVoucher
    from datetime import datetime, time
    
    try:
        v = Voucher.query.get_or_404(voucher_id)
        
        # ✅ BARIKADE UTAMA: Penjual dilarang klaim voucher sendiri
        if v.seller_id == current_user.id:
            return jsonify({
                "status": "error", 
                "message": "Masa klaim voucher sendiri, Puh? Bagikan ke pembeli aja! �"
            }), 400

        # --- Validasi lainnya (sama kayak tadi) ---
        if not v.is_active or v.expired_at < datetime.now():
            return jsonify({"status": "error", "message": "Voucher expired!"}), 400
            
        if v.used_count >= v.quota:
            return jsonify({"status": "error", "message": "Kuota habis!"}), 400

        # Cek batas 5 lembar di dompet
        current_stock = UserVoucher.query.filter_by(
            user_id=current_user.id, 
            voucher_id=voucher_id,
            is_used=False
        ).count()
        
        if current_stock >= 5:
            return jsonify({"status": "error", "message": "Dompet lu udah penuh stok voucher ini!"}), 400

        # Cek batas harian (1x sehari)
        today_start = datetime.combine(datetime.now().date(), time.min)
        already_claimed_today = UserVoucher.query.filter(
            UserVoucher.user_id == current_user.id,
            UserVoucher.voucher_id == voucher_id,
            UserVoucher.claimed_at >= today_start
        ).first()

        if already_claimed_today:
            return jsonify({"status": "error", "message": "Jatah klaim hari ini sudah habis!"}), 400

        # EKSEKUSI KLAIM
        new_claim = UserVoucher(user_id=current_user.id, voucher_id=v.id)
        db.session.add(new_claim)
        db.session.commit()

        return jsonify({"status": "success", "message": "Voucher masuk dompet!"})

    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/api/voucher/get-for-cart', methods=['POST'])
@login_required
def get_voucher_for_cart():
    """
    Ambil voucher yang bisa dipakai di cart berdasarkan:
    1. Voucher user di dompet (UserVoucher)
    2. Filter berdasarkan subtotal per toko
    3. Return voucher yang eligible
    """
    try:
        from datetime import datetime
        from models.voucher import UserVoucher, Voucher
        from sqlalchemy import func
        
        data = request.get_json()
        cart_item_ids = data.get('cart_item_ids', [])
        
        if not cart_item_ids:
            return jsonify({
                'status': 'success',
                'vouchers': []
            })
        
        # 1. Ambil data cart items yang dipilih
        from sqlalchemy.orm import joinedload
        cart_items = Cart.query.options(
            joinedload(Cart.product),
            joinedload(Cart.variant)
        ).filter(
            Cart.id.in_(cart_item_ids),
            Cart.user_id == current_user.id
        ).all()
        
        # 2. Kelompokkan berdasarkan seller_id + hitung subtotal per toko
        seller_subtotals = {}
        for item in cart_items:
            seller_id = item.product.seller_id
            price = item.variant.price if item.variant else item.product.price
            subtotal = price * item.quantity
            
            if seller_id not in seller_subtotals:
                seller_subtotals[seller_id] = 0
            seller_subtotals[seller_id] += subtotal
        
        # 3. Ambil voucher dari dompet user (GROUP BY untuk akumulasi)
        vouchers_grouped = db.session.query(
            Voucher.id,
            Voucher.code,
            Voucher.discount_value,
            Voucher.expired_at,
            Voucher.min_purchase,
            Voucher.seller_id,
            func.count(UserVoucher.id).label('jumlah_stok')
        ).join(UserVoucher, Voucher.id == UserVoucher.voucher_id)\
         .filter(
            UserVoucher.user_id == current_user.id,
            UserVoucher.is_used == False,
            Voucher.is_active == True,
            Voucher.expired_at > datetime.now()
        ).group_by(
            Voucher.id,
            Voucher.code, 
            Voucher.discount_value, 
            Voucher.expired_at,
            Voucher.min_purchase,
            Voucher.seller_id
        ).order_by(Voucher.expired_at.asc()).all()
        
        # 4. Filter voucher yang eligible
        eligible_vouchers = []
        
        for v in vouchers_grouped:
            # VOUCHER TOKO (ada seller_id)
            if v.seller_id:
                # Cek apakah ada barang dari toko ini di cart
                if v.seller_id in seller_subtotals:
                    seller_subtotal = seller_subtotals[v.seller_id]
                    
                    # Cek min_purchase
                    if seller_subtotal >= v.min_purchase:
                        eligible_vouchers.append({
                            'code': v.code,
                            'discount_value': v.discount_value,
                            'min_purchase': v.min_purchase,
                            'expired_at': v.expired_at.strftime('%d %b %Y'),
                            'jumlah_stok': v.jumlah_stok,
                            'seller_id': v.seller_id,
                            'discount_type': 'toko'
                        })
            
            # VOUCHER MARKETPLACE (seller_id = None)
            else:
                total_cart = sum(seller_subtotals.values())
                if total_cart >= v.min_purchase:
                    eligible_vouchers.append({
                        'code': v.code,
                        'discount_value': v.discount_value,
                        'min_purchase': v.min_purchase,
                        'expired_at': v.expired_at.strftime('%d %b %Y'),
                        'jumlah_stok': v.jumlah_stok,
                        'seller_id': None,
                        'discount_type': 'marketplace'
                    })
        
        return jsonify({
            'status': 'success',
            'vouchers': eligible_vouchers,
            'seller_subtotals': seller_subtotals  # Untuk debug
        })
    
    except Exception as e:
        print(f"ERROR GET VOUCHER FOR CART: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({
            'status': 'error',
            'message': str(e)
        }), 500

if __name__ == '__main__':
    os.makedirs(os.path.join(BASE_DIR, 'instance'), exist_ok=True)
    # with app.app_context():
    #     db.create_all()
    
    # Tambahkan parameter host dan port secara eksplisit
    app.run(host='0.0.0.0', port=5000, debug=True)