import asyncio
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog
from datetime import datetime
import binascii
import os

import bleak

# ----------------------------- BLE Manager -----------------------------
class BLEManager:
    """Управляет BLE‑сканированием и подключением к браслету."""

    def __init__(self, on_heart_rate, device_queue):
        self.on_heart_rate = on_heart_rate      # callback(bpm) вызывается при новом пульсе
        self.device_queue = device_queue        # queue.Queue() для передачи списка устройств в GUI

        self._client: bleak.BleakClient | None = None
        self._scanning = False
        self._connected = False

        # Запуск event loop в отдельном потоке
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    # --- Сканирование ---
    def start_scan(self, duration=5.0):
        """Запустить сканирование (вызывается из GUI)."""
        if self._scanning:
            return
        asyncio.run_coroutine_threadsafe(self._scan(duration), self._loop)

    async def _scan(self, duration):
        self._scanning = True
        devices = {}
        def detection_callback(device, advertisement_data):
            if device.name:   # показываем только устройства с именем
                devices[device.address] = device.name
                # Выводим информацию об обнаруженном устройстве
                print(f"[SCAN] Найдено устройство: {device.name} ({device.address})")
                print(f"[SCAN] Данные рекламы: {advertisement_data}")
                if advertisement_data.manufacturer_data:
                    print(f"[SCAN] Данные производителя: {advertisement_data.manufacturer_data}")
                if advertisement_data.service_data:
                    print(f"[SCAN] Данные сервисов: {advertisement_data.service_data}")

        scanner = bleak.BleakScanner(detection_callback=detection_callback)
        print("[SCAN] Запуск сканирования...")
        await scanner.start()
        await asyncio.sleep(duration)
        await scanner.stop()
        print(f"[SCAN] Сканирование завершено. Найдено устройств: {len(devices)}")

        # Отправляем найденные устройства в GUI (через очередь)
        self.device_queue.put(devices)
        self._scanning = False

    # --- Подключение ---
    def connect(self, address: str):
        """Подключиться к устройству (вызывается из GUI)."""
        if self._connected:
            return
        print(f"[CONNECT] Попытка подключения к {address}")
        asyncio.run_coroutine_threadsafe(self._connect(address), self._loop)

    async def _connect(self, address: str):
        try:
            print(f"[CONNECT] Создание клиента для {address}")
            self._client = bleak.BleakClient(address)
            
            print(f"[CONNECT] Подключение...")
            await self._client.connect()
            self._connected = True
            print(f"[CONNECT] Подключено успешно!")
            
            # Выводим информацию о всех сервисах и характеристиках
            print("\n" + "="*60)
            print("[SERVICES] Список всех сервисов и характеристик:")
            print("="*60)
            for service in self._client.services:
                print(f"\nСервис: {service.uuid}")
                print(f"  Описание: {service.description}")
                for char in service.characteristics:
                    print(f"  Характеристика: {char.uuid}")
                    print(f"    Свойства: {char.properties}")
                    if char.description:
                        print(f"    Описание: {char.description}")
                    
                    # Пытаемся прочитать значение характеристики
                    try:
                        if 'read' in char.properties:
                            value = await self._client.read_gatt_char(char.uuid)
                            print(f"    Значение (hex): {binascii.hexlify(value).decode()}")
                            print(f"    Значение (raw): {value}")
                    except Exception as e:
                        print(f"    Ошибка чтения: {e}")
            
            print("="*60 + "\n")

            # Ищем характеристику Heart Rate Measurement (UUID 0x2A37)
            hr_char = None
            for service in self._client.services:
                for char in service.characteristics:
                    if char.uuid == "00002a37-0000-1000-8000-00805f9b34fb":
                        hr_char = char
                        print(f"[HR] Найдена характеристика пульса: {char.uuid}")
                        break
                if hr_char:
                    break

            if hr_char is None:
                print("[ERROR] Характеристика пульса не найдена")
                self._on_error("Характеристика пульса не найдена")
                await self._client.disconnect()
                self._connected = False
                return

            # Подписываемся на уведомления
            print(f"[HR] Подписка на уведомления от {hr_char.uuid}")
            await self._client.start_notify(hr_char.uuid, self._hr_notification_handler)
            
            # Также подписываемся на все уведомления, которые могут быть
            for service in self._client.services:
                for char in service.characteristics:
                    if 'notify' in char.properties and char.uuid != "00002a37-0000-1000-8000-00805f9b34fb":
                        print(f"[NOTIFY] Подписка на уведомления от {char.uuid}")
                        try:
                            await self._client.start_notify(char.uuid, self._generic_notification_handler)
                        except Exception as e:
                            print(f"[NOTIFY] Не удалось подписаться на {char.uuid}: {e}")
            
            # Читаем все доступные характеристики
            print("\n[READ] Чтение всех доступных характеристик:")
            for service in self._client.services:
                for char in service.characteristics:
                    if 'read' in char.properties:
                        try:
                            value = await self._client.read_gatt_char(char.uuid)
                            print(f"  {char.uuid}: {binascii.hexlify(value).decode()} ({value})")
                        except Exception as e:
                            print(f"  {char.uuid}: Ошибка чтения - {e}")
            print()
                            
        except Exception as e:
            print(f"[ERROR] Ошибка подключения: {e}")
            self._on_error(f"Ошибка подключения: {e}")
            self._connected = False

    def _generic_notification_handler(self, sender, data):
        """Обработчик для всех уведомлений."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        hex_data = binascii.hexlify(data).decode()
        print(f"[NOTIFY] {timestamp} - UUID: {sender.uuid}")
        print(f"  HEX: {hex_data}")
        print(f"  RAW: {data}")
        print(f"  Длина: {len(data)} байт")
        
        # Пытаемся интерпретировать данные
        if len(data) > 0:
            print(f"  Первый байт: 0x{data[0]:02x} ({data[0]})")
            if len(data) > 1:
                print(f"  Второй байт: 0x{data[1]:02x} ({data[1]})")
            if len(data) > 2:
                print(f"  Третий байт: 0x{data[2]:02x} ({data[2]})")
        print()

    def _hr_notification_handler(self, sender, data):
        """Разбор данных пульса согласно спецификации Heart Rate Measurement."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        print(f"[HR] {timestamp} - Получены данные пульса:")
        print(f"  HEX: {binascii.hexlify(data).decode()}")
        print(f"  RAW: {data}")
        print(f"  Длина: {len(data)} байт")
        
        flags = data[0]
        print(f"  Флаги: 0x{flags:02x} (bin: {bin(flags)[2:].zfill(8)})")
        
        hr_format = flags & 0x01   # 0 = UINT8, 1 = UINT16
        print(f"  Формат пульса: {'UINT16' if hr_format else 'UINT8'}")
        
        if hr_format == 0:
            bpm = data[1]
            offset = 2
        else:
            bpm = int.from_bytes(data[1:3], byteorder='little')
            offset = 3
        
        print(f"  Пульс: {bpm} уд/мин")
        
        # Проверяем наличие других полей
        if len(data) > offset:
            print(f"  Дополнительные данные ({len(data) - offset} байт): {data[offset:]}")
            
        # Проверяем наличие энергозатрат (если есть флаг)
        if flags & 0x08:  # Energy Expended присутствует
            if len(data) >= offset + 2:
                energy = int.from_bytes(data[offset:offset+2], byteorder='little')
                print(f"  Энергозатраты: {energy} кДж")
                offset += 2
        
        # Проверяем наличие интервалов RR (если есть флаг)
        if flags & 0x10:  # RR-Interval присутствует
            rr_intervals = []
            while offset + 2 <= len(data):
                rr = int.from_bytes(data[offset:offset+2], byteorder='little')
                rr_intervals.append(rr)
                offset += 2
            if rr_intervals:
                print(f"  RR-интервалы (мс): {rr_intervals}")
                print(f"  Средний RR: {sum(rr_intervals)/len(rr_intervals):.2f} мс")
                print(f"  ЧСС по RR: {60000/(sum(rr_intervals)/len(rr_intervals)):.2f} уд/мин")
        
        print()

        # Передаём значение в GUI (обратный вызов)
        self.on_heart_rate(bpm)

    def _on_error(self, msg):
        print(f"[ERROR] {msg}")

    def disconnect(self):
        if self._client and self._connected:
            print("[DISCONNECT] Отключение...")
            asyncio.run_coroutine_threadsafe(self._disconnect(), self._loop)

    async def _disconnect(self):
        await self._client.disconnect()
        self._connected = False
        print("[DISCONNECT] Отключено")

    def stop(self):
        print("[STOP] Остановка BLE менеджера")
        self._loop.call_soon_threadsafe(self._loop.stop)


# ----------------------------- GUI -----------------------------
class HeartRateApp:
    LOG_FILE_NAME = "heart_rate_log.txt"      # имя файла лога (в выбранной папке)
    CURRENT_HR_FILE_NAME = "current_hr.txt"   # файл для текущего пульса

    def __init__(self, root):
        self.root = root
        self.root.title("Huawei Band 10 – Пульс")

        # Очередь для передачи устройств из BLE‑потока
        self.device_queue = queue.Queue()
        # Словарь для комбобокса: "имя (адрес)" -> адрес
        self.device_map = {}

        # BLE‑менеджер
        self.ble = BLEManager(on_heart_rate=self.on_heart_rate,
                              device_queue=self.device_queue)

        # --- Элементы интерфейса ---
        frame_top = ttk.Frame(root, padding=10)
        frame_top.pack(fill=tk.X)

        ttk.Label(frame_top, text="Устройства Bluetooth:").pack(anchor=tk.W)

        self.combo = ttk.Combobox(frame_top, state="readonly", width=40)
        self.combo.pack(fill=tk.X, pady=5)
        self.combo.bind("<<ComboboxSelected>>", self._on_device_selected)

        btn_frame = ttk.Frame(frame_top)
        btn_frame.pack(fill=tk.X, pady=5)

        self.scan_btn = ttk.Button(btn_frame, text="Сканировать", command=self.start_scan)
        self.scan_btn.pack(side=tk.LEFT, padx=5)

        self.connect_btn = ttk.Button(btn_frame, text="Подключить", command=self.connect, state=tk.DISABLED)
        self.connect_btn.pack(side=tk.LEFT, padx=5)

        self.disconnect_btn = ttk.Button(btn_frame, text="Отключить", command=self.disconnect, state=tk.DISABLED)
        self.disconnect_btn.pack(side=tk.LEFT, padx=5)

        # Отображение пульса
        self.hr_label = ttk.Label(root, text="Пульс: ---", font=("Arial", 24))
        self.hr_label.pack(pady=20)

        # --- Настройки логирования ---
        log_frame = ttk.LabelFrame(root, text="Логирование", padding=5)
        log_frame.pack(fill=tk.X, padx=10, pady=5)

        # Путь к папке логов
        path_frame = ttk.Frame(log_frame)
        path_frame.pack(fill=tk.X, pady=2)

        ttk.Label(path_frame, text="Папка для логов:").pack(side=tk.LEFT)

        self.log_path_var = tk.StringVar(value=os.getcwd())  # по умолчанию текущая директория
        path_entry = ttk.Entry(path_frame, textvariable=self.log_path_var, width=40)
        path_entry.pack(side=tk.LEFT, padx=5, fill=tk.X, expand=True)

        browse_btn = ttk.Button(path_frame, text="Обзор...", command=self._browse_log_folder)
        browse_btn.pack(side=tk.LEFT, padx=5)

        # Галочка "Включить запись лога"
        self.log_enabled_var = tk.BooleanVar(value=True)
        log_check = ttk.Checkbutton(log_frame, text="Включить запись лога",
                                    variable=self.log_enabled_var)
        log_check.pack(anchor=tk.W, pady=2)

        # Кнопка "Сохранить лог" (для ручного сохранения накопленных данных, если нужно)
        # Можно оставить как доп. функцию, но мы уже имеем автоматическую запись.
        # Оставим для совместимости или уберём. Я оставлю, но можно удалить.

        # Запуск периодической проверки очереди устройств
        self._poll_devices()

        # Корректное завершение при закрытии окна
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _browse_log_folder(self):
        """Открывает диалог выбора папки и обновляет путь."""
        folder = filedialog.askdirectory(initialdir=self.log_path_var.get(),
                                         title="Выберите папку для сохранения логов")
        if folder:
            self.log_path_var.set(folder)

    def start_scan(self):
        print("\n[GUI] Нажата кнопка Сканировать")
        self.scan_btn.config(state=tk.DISABLED, text="Сканирую...")
        self.device_map.clear()
        self.combo.set("")
        self.connect_btn.config(state=tk.DISABLED)
        self.ble.start_scan(duration=5)
        # Через 5 секунд кнопка снова станет активной (можно вернуть состояние по окончании)
        self.root.after(5500, self._scan_finished)

    def _scan_finished(self):
        print("[GUI] Сканирование завершено")
        self.scan_btn.config(state=tk.NORMAL, text="Сканировать")

    def _poll_devices(self):
        """Периодически забираем список устройств из очереди и обновляем комбобокс."""
        try:
            while True:
                devices = self.device_queue.get_nowait()
                self._update_combobox(devices)
        except queue.Empty:
            pass
        self.root.after(200, self._poll_devices)

    def _update_combobox(self, devices: dict):
        """Заполняем комбобокс найденными устройствами."""
        print(f"[GUI] Обновление списка устройств: {len(devices)} устройств")
        self.device_map.clear()
        values = []
        for addr, name in devices.items():
            display = f"{name} ({addr})"
            self.device_map[display] = addr
            values.append(display)
            print(f"  - {display}")
        self.combo["values"] = values
        if values:
            self.combo.current(0)
            self.connect_btn.config(state=tk.NORMAL)
            print(f"[GUI] Выбрано первое устройство: {values[0]}")

    def _on_device_selected(self, event):
        print(f"[GUI] Выбрано устройство: {self.combo.get()}")

    def connect(self):
        display = self.combo.get()
        if not display:
            return
        addr = self.device_map.get(display)
        if addr:
            print(f"\n[GUI] Подключение к {display}")
            self.connect_btn.config(state=tk.DISABLED)
            self.scan_btn.config(state=tk.DISABLED)
            self.ble.connect(addr)
            self.disconnect_btn.config(state=tk.NORMAL)

    def disconnect(self):
        print("\n[GUI] Отключение")
        self.ble.disconnect()
        self.connect_btn.config(state=tk.NORMAL)
        self.scan_btn.config(state=tk.NORMAL)
        self.disconnect_btn.config(state=tk.DISABLED)
        self.hr_label.config(text="Пульс: ---")

    def on_heart_rate(self, bpm):
        """Callback вызывается из BLE‑потока при каждом измерении пульса."""
        # Обновление GUI
        self.root.after(0, self._update_hr_label, bpm)
        # Запись в лог (если включено)
        self._log_hr(bpm)
        # Запись текущего пульса в отдельный файл (всегда)
        self._write_current_hr(bpm)

    def _update_hr_label(self, bpm):
        self.hr_label.config(text=f"Пульс: {bpm} уд/мин")

    def _log_hr(self, bpm):
        """Запись в основной лог-файл, если включено."""
        if not self.log_enabled_var.get():
            return
        log_dir = self.log_path_var.get()
        if not log_dir:
            return
        log_file = os.path.join(log_dir, self.LOG_FILE_NAME)
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(f"{timestamp} - {bpm} bpm\n")
        except Exception as e:
            print(f"[ERROR] Не удалось записать в лог: {e}")

    def _write_current_hr(self, bpm):
        """Запись только текущего значения пульса (перезапись)."""
        log_dir = self.log_path_var.get()
        if not log_dir:
            return
        hr_file = os.path.join(log_dir, self.CURRENT_HR_FILE_NAME)
        try:
            with open(hr_file, "w", encoding="utf-8") as f:
                f.write(str(bpm))
        except Exception as e:
            print(f"[ERROR] Не удалось записать текущий пульс: {e}")

    def save_log(self):
        """Сохраняет все полученные данные в файл (ручной дамп)."""
        # Этот метод оставлен для совместимости, но теперь логи пишутся автоматически.
        # Можно его убрать или оставить как кнопку "Экспорт".
        # Я оставлю, но он не используется в интерфейсе, можно убрать.
        pass

    def on_close(self):
        print("\n[GUI] Закрытие приложения")
        self.ble.stop()
        self.root.destroy()


if __name__ == "__main__":
    print("Запуск приложения...")
    root = tk.Tk()
    app = HeartRateApp(root)
    root.mainloop()