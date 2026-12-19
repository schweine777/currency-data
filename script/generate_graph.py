import os
import sys
import subprocess
import importlib

def install_dependencies():
    """
    필요한 라이브러리가 설치되어 있는지 확인하고, 없으면 자동으로 설치합니다.
    """
    required_packages = ["yfinance", "matplotlib", "pandas", "requests"]
    missing_packages = []

    for package in required_packages:
        try:
            importlib.import_module(package)
        except ImportError:
            missing_packages.append(package)

    if missing_packages:
        print(f"Missing packages found: {missing_packages}. Installing...")
        try:
            # --break-system-packages 플래그를 추가하여 macOS/Linux의 PEP 668 제한을 우회합니다.
            # 이는 시스템 환경에 패키지를 강제로 설치하므로, 가급적 가상환경 사용을 권장합니다.
            subprocess.check_call([sys.executable, "-m", "pip", "install"] + missing_packages + ["--break-system-packages"])
            print("Dependencies installed successfully.")
        except subprocess.CalledProcessError as e:
            print(f"Failed to install dependencies: {e}")
            print("Please install them manually using: pip install " + " ".join(missing_packages))
            sys.exit(1)

# 의존성 체크를 먼저 수행
install_dependencies()

import yfinance as yf
import matplotlib.pyplot as plt
import pandas as pd
from datetime import datetime
import requests
import time

def send_telegram_message(message):
    """
    텔레그램 봇을 통해 메시지를 전송합니다.
    환경변수 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID가 필요합니다.
    """
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    
    if not token or not chat_id:
        print("Telegram configuration missing. Skipping notification.")
        return

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": chat_id, "text": message}
    
    try:
        response = requests.post(url, json=payload)
        response.raise_for_status()
    except Exception as e:
        print(f"Failed to send Telegram message: {e}")

def generate_all_currency_graphs(currency_list):
    """
    제공된 통화 목록에 대해 환율 그래프를 생성합니다. (실패 시 3회 재시도)
    """
    base_output_dir = "graph"
    
    for code in currency_list:
        max_retries = 3
        retry_count = 0
        success = False
        
        while retry_count < max_retries and not success:
            try:
                # 폴더 이름은 영문 소문자 표기 (ex: usd, npr)
                folder_name = code.lower()
                currency_dir = os.path.join(base_output_dir, folder_name)
                
                if not os.path.exists(currency_dir):
                    os.makedirs(currency_dir, exist_ok=True)
                
                ticker = f"{code}KRW=X"
                
                # 100단위 환율 통화 리스트
                unit_100_currencies = ["JPY", "VND", "IDR"]
                is_100_unit = code in unit_100_currencies
                
                print(f"\n>>> Generating graphs for {code} (Attempt {retry_count + 1})...")
                generate_currency_graphs_for_code(ticker_symbol=ticker, currency_code=code, output_path=currency_dir, base_filename=code, is_100_unit=is_100_unit)
                
                success = True # 여기까지 오면 성공
            except Exception as e:
                retry_count += 1
                print(f"  Error generating graphs for {code}: {e}")
                if retry_count < max_retries:
                    print(f"  Retrying in 5 seconds...")
                    time.sleep(5)
                else:
                    error_msg = f"❌ [Graph Generator] Failed to generate graphs for {code} after {max_retries} attempts.\nError: {str(e)}"
                    send_telegram_message(error_msg)

def generate_currency_graphs_for_code(ticker_symbol, currency_code, output_path, base_filename, is_100_unit=False):
    """
    특정 통화의 기간별 그래프를 생성하여 지정된 폴더에 저장합니다.
    """
    # 기간 및 최적 샘플링 간격 설정 (긴 기간에서도 튀지 않고 자연스러운 곡선 유지)
    periods = [
        ("1주", "1wk", "1h"),
        ("1개월", "1mo", "1h"),
        ("3개월", "3mo", "1d"),
        ("6개월", "6mo", "1d"),
        ("1년", "1y", "1d"),
        ("3년", "3y", "1d"),
        ("5년", "5y", "1d"),
        ("10년", "10y", "1d"),
    ]

    # 현재 시간 (한국 시간)
    now = datetime.now().astimezone(pd.Timestamp.now(tz='Asia/Seoul').tz)

    # 유효 데이터 추출 헬퍼 함수
    def get_valid_series(df, col='Close'):
        if df is None or df.empty:
            return pd.Series(dtype='float64')
        if col in df.columns:
            s = df[col].dropna()
        else:
            try:
                s = df.xs(col, axis=1, level=0).dropna()
            except:
                return pd.Series(dtype='float64')
        if isinstance(s, pd.DataFrame):
            s = s.iloc[:, 0]
        return s

    def to_kst_index(index):
        if index.tz is None:
            return index.tz_localize('UTC').tz_convert('Asia/Seoul')
        return index.tz_convert('Asia/Seoul')

    def clean_outliers(series):
        if len(series) < 5:
            return series
        # 1차: 전체 중앙값 기준 극단적 이상치 제거 (0.1x ~ 10x)
        med = series.median()
        if med > 0:
            series = series[(series >= med * 0.1) & (series <= med * 10.0)]
        if len(series) < 7:
            return series
        # 2차: 로컬 이동 중앙값 기준 단발성 스파이크 제거 (0.5x ~ 2.0x)
        # 최근 3개 포인트는 방금 일어난 실제 급변을 보존하기 위해 로컬 필터에서 제외
        s = series.sort_index()
        rolling_med = s.rolling(window=7, center=True, min_periods=3).median()
        valid_mask = (s >= rolling_med * 0.5) & (s <= rolling_med * 2.0)
        valid_mask.iloc[-3:] = True
        return s[valid_mask]

    def downsample_preserving_extrema(series, max_points=85):
        """
        지글지글한 노이즈를 줄이기 위해 시계열을 구간별 평균으로 다운샘플링하되,
        원본 데이터의 시작점, 끝점, 전체 최고점, 전체 최저점은 반드시 정확히 보존합니다.
        """
        s = series.sort_index()
        n = len(s)
        if n <= max_points:
            return s

        max_idx = s.idxmax()
        max_val = float(s.loc[max_idx])
        min_idx = s.idxmin()
        min_val = float(s.loc[min_idx])
        first_idx = s.index[0]
        first_val = float(s.iloc[0])
        last_idx = s.index[-1]
        last_val = float(s.iloc[-1])

        # 버킷 수 계산 (각 버킷의 평균값으로 매끄러운 추세 생성)
        num_buckets = max(10, max_points - 4)
        bucket_edges = [int(round(i * n / num_buckets)) for i in range(num_buckets + 1)]

        points = []
        for i in range(num_buckets):
            start, end = bucket_edges[i], bucket_edges[i + 1]
            if start >= end:
                continue
            chunk = s.iloc[start:end]
            chunk_idx = chunk.index

            # 이 버킷에 전체 최고점/최저점이 포함되면 평균 대신 실제 극값을 사용
            has_max = (max_idx >= chunk_idx[0]) and (max_idx <= chunk_idx[-1])
            has_min = (min_idx >= chunk_idx[0]) and (min_idx <= chunk_idx[-1])

            if has_max or has_min:
                if has_max:
                    points.append((max_idx, max_val))
                if has_min and min_idx != max_idx:
                    points.append((min_idx, min_val))
            else:
                mid_pos = len(chunk) // 2
                points.append((chunk_idx[mid_pos], float(chunk.mean())))

        # 시작점/끝점 보존 (이미 포함되어 있지 않은 경우 추가)
        existing_timestamps = {pt[0] for pt in points}
        if first_idx not in existing_timestamps:
            points.append((first_idx, first_val))
        if last_idx not in existing_timestamps:
            points.append((last_idx, last_val))

        points.sort(key=lambda x: x[0])
        idx_list, val_list = zip(*points)
        return pd.Series(val_list, index=pd.DatetimeIndex(idx_list))

    # 기간별 목표 포인트 수 (지글지글하지 않고 추세가 잘 보이도록 조정)
    period_target_points = {
        "1wk": 80,
        "1mo": 80,
        "3mo": 75,
        "6mo": 75,
        "1y": 80,
        "3y": 90,
        "5y": 95,
        "10y": 110,
    }

    for label, period, interval in periods:
        filename = f"{base_filename}_{period}.png"
        filepath = os.path.join(output_path, filename)
        
        try:
            # 1. 데이터 다운로드
            data = yf.download(tickers=ticker_symbol, period=period, interval=interval, progress=False)
            valid_close = clean_outliers(get_valid_series(data, 'Close'))

            # 2순위: 직접 환율 데이터가 부족하면 교차 환율(Cross Rate) 계산 (USD 기준)
            if len(valid_close) < 2 and currency_code != "USD":
                print(f"  Note: Direct ticker {ticker_symbol} has insufficient data ({len(valid_close)} pts). Attempting cross-rate...")
                
                # USD/KRW 및 대상 통화 USD 환율 다운로드
                usd_krw = yf.download(tickers="USDKRW=X", period=period, interval=interval, progress=False)
                target_usd = yf.download(tickers=f"{currency_code}=X", period=period, interval=interval, progress=False)
                
                s_usd_close = clean_outliers(get_valid_series(usd_krw, 'Close'))
                s_target_close = clean_outliers(get_valid_series(target_usd, 'Close'))

                direct_usd_list = ["EUR", "GBP", "AUD", "NZD"]

                if not s_usd_close.empty and not s_target_close.empty:
                    df_usd = s_usd_close.to_frame(name='USD_KRW').sort_index()
                    df_target = s_target_close.to_frame(name='TARGET_USD').sort_index()
                    
                    combined = pd.merge_asof(
                        df_usd,
                        df_target,
                        left_index=True, right_index=True, direction='nearest'
                    )
                    
                    if currency_code in direct_usd_list:
                        combined['Close'] = combined['USD_KRW'] * combined['TARGET_USD']
                    else:
                        combined['Close'] = combined['USD_KRW'] / combined['TARGET_USD']
                    
                    valid_close = clean_outliers(combined['Close'].dropna())

            # 최종 데이터 확인 (2개 미만이면 그래프 생성 불가 및 기존 파일 삭제)
            if len(valid_close) < 2:
                print(f"  Insufficient data ({len(valid_close)} pts) for {currency_code} ({period}). Skipping and removing stale file.")
                if os.path.exists(filepath):
                    os.remove(filepath)
                continue

            # KST 시간대 변환
            valid_close.index = to_kst_index(valid_close.index)

            # 100단위 환율 처리 (엔화, 베트남 동 등)
            if is_100_unit:
                valid_close = valid_close * 100
                unit_label = " (per 100 units)"
            else:
                unit_label = ""

            # 원본 종가 기준 정확한 최고값 / 최저값 및 시점 산출
            max_val = float(valid_close.max())
            max_idx = valid_close.idxmax()
            min_val = float(valid_close.min())
            min_idx = valid_close.idxmin()

            # 극값 보존 다운샘플링 적용
            target_pts = period_target_points.get(period, 85)
            plot_series = downsample_preserving_extrema(valid_close, max_points=target_pts)

            # 그래프 그리기
            plt.figure(figsize=(12, 6))
            ax = plt.gca()
            ax.plot(plot_series.index, plot_series.values, color='red', linewidth=1.8, zorder=3)

            # 최고/최저 수평 가이드선
            ax.axhline(max_val, color='darkred', linestyle=':', linewidth=1.1, alpha=0.6, zorder=2)
            ax.axhline(min_val, color='blue', linestyle=':', linewidth=1.1, alpha=0.6, zorder=2)

            # 최고/최저점 마커
            ax.scatter(max_idx, max_val, color='darkred', s=55, zorder=5)
            ax.scatter(min_idx, min_val, color='blue', s=55, zorder=5)

            # X축 범위 및 동적 라벨 배치 계산
            x_min = plot_series.index.min()
            x_max = max(now, plot_series.index.max())
            total_span = (x_max - x_min).total_seconds() or 1.0

            def annotate_extremum(idx, val, prefix, color, is_high):
                rel_x = (idx - x_min).total_seconds() / total_span
                if rel_x > 0.65:
                    ha = 'right'
                    dx = -8
                else:
                    ha = 'left'
                    dx = 8
                va = 'bottom' if is_high else 'top'
                dy = 8 if is_high else -8
                date_str = idx.strftime('%y-%m-%d')
                label_text = f"{prefix}: {val:,.2f} ({date_str})"
                ax.annotate(
                    label_text,
                    xy=(idx, val),
                    xytext=(dx, dy),
                    textcoords='offset points',
                    color=color,
                    fontweight='bold',
                    fontsize=9.5,
                    ha=ha,
                    va=va,
                    bbox=dict(boxstyle='round,pad=0.25', facecolor='white', edgecolor=color, alpha=0.9, linewidth=0.8),
                    zorder=6,
                )

            annotate_extremum(max_idx, max_val, "High", "darkred", is_high=True)
            annotate_extremum(min_idx, min_val, "Low", "blue", is_high=False)

            # Y축 상·하단 여백 확보 (라벨 잘림 방지)
            y_span = max_val - min_val
            y_pad = y_span * 0.14 if y_span > 0 else (abs(max_val) * 0.05 or 1.0)
            ax.set_ylim(min_val - y_pad, max_val + y_pad)

            ax.set_xlabel("Date (KST)", fontsize=10)
            ax.set_ylabel(f"Exchange Rate{unit_label}", fontsize=10)
            ax.grid(True, linestyle='--', alpha=0.35)
            
            import matplotlib.dates as mdates
            # X축 포맷 설정
            ax.xaxis.set_major_formatter(mdates.DateFormatter('%y-%m-%d'))
            
            # 그래프의 오른쪽 끝을 오늘 날짜로 강제 확장
            ax.set_xlim(x_min, x_max)
            
            plt.gcf().autofmt_xdate()
            plt.tight_layout()

            # 파일 저장 (기존 파일이 있으면 삭제 후 저장)
            if os.path.exists(filepath):
                os.remove(filepath)
            
            plt.savefig(filepath)
            plt.close()
            
            print(f"  Saved: {filename}")

        except Exception as e:
            print(f"  Error processing {period}: {e}")

if __name__ == "__main__":
    # 텔레그램 즉시 테스트 기능 (ex: python3 generate_graphs.py test_telegram)
    if len(sys.argv) > 1 and sys.argv[1].lower() == "test_telegram":
        print("Sending test Telegram message...")
        send_telegram_message("🔔 [Graph Generator] Telegram notification test successful!")
        sys.exit(0)

    # 네이버 금융 제공 전체 국가/통화 목록 (달러인덱스 제외)
    full_currency_list = [
        "USD", "EUR", "JPY", "CNY", "HKD", "TWD", "SGD", "THB", "VND", "PHP", 
        "INR", "IDR", "MYR", "MOP", "MNT", "MMK", "KHR", "KZT", "UZS", "PKR", 
        "BDT", "LKR", "NPR", "AUD", "NZD", "FJD", "GBP", "CHF", "SEK", "NOK", 
        "DKK", "RUB", "HUF", "PLN", "CZK", "RON", "TRY", "CAD", "MXN", "BRL", 
        "CLP", "COP", "SAR", "AED", "KWD", "BHD", "OMR", "JOD", "ILS", "EGP", 
        "ZAR", "DZD", "KES", "TZS", "ETB", "LYD"
    ]

    # 명령행 인자 처리 (ex: python3 generate_graphs.py usd rub)
    if len(sys.argv) > 1:
        selected_currencies = [arg.upper() for arg in sys.argv[1:]]
        
        # 유효한 인자만 필터링
        target_list = [c for c in selected_currencies if c in full_currency_list]
        
        if not target_list:
            print(f"No valid currency codes found in: {sys.argv[1:]}")
            print(f"Available codes: {full_currency_list}")
            sys.exit(1)
            
        print(f"Generating graphs for selected: {target_list}")
        generate_all_currency_graphs(target_list)
    else:
        # 인자가 없으면 기본 전체 리스트 사용
        print("No arguments provided. Generating graphs for all currencies...")
        generate_all_currency_graphs(full_currency_list)
    
    print("\nAll tasks completed.")
