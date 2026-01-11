from flask import Blueprint, render_template, request, redirect, url_for, flash, session 
from werkzeug.security import generate_password_hash, check_password_hash
from flask_login import login_user, logout_user, login_required # Tambahkan login_required agar aman
from extensions import db
from models.user import User

auth_bp = Blueprint('auth', __name__)


# REGISTER (SEMUA JADI PEMBELI)
@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        if request.form['password'] != request.form['confirm_password']:
            flash('Password tidak sama')
            return redirect(url_for('auth.register'))

        user = User(
            username=request.form['username'],
            email=request.form['email'],
            password=generate_password_hash(request.form['password']),
            role='pembeli',
            seller_status='none'
        )
        db.session.add(user)
        db.session.commit()
        flash('Registrasi berhasil, silakan login')
        return redirect(url_for('auth.login'))

    return render_template('auth/register.html')


# LOGIN
@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        user = User.query.filter_by(email=request.form['email']).first()

        # 1️⃣ User tidak ditemukan
        if not user:
            flash('Email atau password salah')
            return render_template('auth/login.html')

        # 2️⃣ Akun dinonaktifkan admin
        if not user.is_active:
            flash('Akun Anda dinonaktifkan oleh admin')
            return render_template('auth/login.html')

        # 3️⃣ Password salah
        if not check_password_hash(user.password, request.form['password']):
            flash('Email atau password salah')
            return render_template('auth/login.html')

        # 4️⃣ Login sukses
        login_user(user)

        # 🚨 5️⃣ WAJIB GANTI PASSWORD (INI KUNCI)
        if user.force_reset:
            flash(
                'Password akun Anda telah direset oleh admin. '
                'Silakan login menggunakan password sementara dan segera ubah password Anda.'
            )
            return redirect('/reset-password')

        # 6️⃣ Redirect sesuai role
        if user.role == 'admin':
            return redirect('/admin/dashboard')
        elif user.role == 'penjual' and user.seller_status == 'approved':
            return redirect('/')
        else:
            return redirect('/')

    return render_template('auth/login.html')




@auth_bp.route('/logout')
@login_required
def logout():
    # 2. Hapus semua data session (termasuk isi keranjang)
    session.clear() 
    
    # Keluar dari Flask-Login
    logout_user()
    
    flash('Anda telah berhasil keluar', 'success')
    return redirect(url_for('auth.login'))
