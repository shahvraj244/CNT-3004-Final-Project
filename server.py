#!/usr/bin/env python3
#server.py

#Each client will be handled in a separate thread, 
#so many clients can talk to the server at the same time. 
#The server will listen for incoming connections on a specified
#port and create a new thread for each client that connects.
import os
import socket
import sys
import threading
import time
from analysis import (TransferTimePredictor, collector, format_comparison,
                      print_summary)
from file_commands import handle_command
from protocol import ProtocolError, err, recv_msg, send_msg

# 0.0.0.0 basically mean it will listen on all available interfaces.
host = '0.0.0.0'
port = 3300
IDLE_TIMEOUT = 300  # seconds a client may stay silent between commands


#Client connection handler function. This function will be run in a 
#separate thread for each client that connects to the server.
clients = {}
clients_lock = threading.Lock()
 
 
def handle_client(connection, addr):
    """Runs independently: talks to one client until they disconnect."""
    connection.settimeout(IDLE_TIMEOUT) #silent clients will be disconnected after 5 min
    connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    client_name = f'{addr[0]}:{addr[1]}'
    collector.record('connect', client=client_name)
    with clients_lock:
        clients[addr] = connection
        print(f'[*] Established connection from IP {addr[0]} port: {addr[1]} '
              f'(clients connected: {len(clients)})')
    try:
        with connection:
            while True:
                message = recv_msg(connection)#wait for one mesg to be rec from this person
                if message is None:#person is gone
                    break
                print('[*] Data received from {}: {}'.format(addr[1], message))
                start = time.perf_counter()
                try:
                    # connection is passed so upload/download can send and receive file bytes
                    reply = handle_command(message, connection, client=client_name)
                except (OSError, ProtocolError):
                    #covers timeouts and lost connections: a reply would land in the
                    #middle of file bytes and corrupt the stream, so end the session
                    raise  #this session can't continue, handled below
                except Exception as e:
                    print(f'[!] Error occurred while handling command: {e}')
                    reply = err('Error occurred while handling command.')
                # ok() replies start with 'OK ', err() replies with 'ERR '
                collector.record(
                    'command',
                    client=client_name,
                    duration_s=time.perf_counter() - start,
                    success=reply.startswith('OK '),
                    details=message.strip().split()[0] if message.strip() else '',
                )
                send_msg(connection, reply)
    except ProtocolError as e:
        print(f'[!] Client {addr[1]} sent a bad message: {e}')
    except socket.timeout:
        print(f'[!] Client {addr[1]} timed out')
    except (ConnectionError, OSError):  # covers reset, aborted and broken-pipe disconnects
        print(f'[!] Client {addr[1]} dropped the connection unexpectedly')
    finally:
        with clients_lock:
            clients.pop(addr, None)
            print(f'[*] Client {addr[1]} disconnected (clients connected: {len(clients)})')
        collector.record('disconnect', client=client_name)

MENU = """
=========================================================
 Extra credit: analysis menu
   1) Predict transfer time (AI prediction vs measured)
   2) Show collected statistics summary
   0) Quit server
========================================================="""


def _ask(prompt, default, cast=str):
    """Read one value from the console, falling back to a default."""
    raw = input(f'{prompt} [{default}]: ').strip()
    return cast(raw) if raw else default


def analysis_menu():
    """Console menu: LLM transfer-time prediction and stats review.

    Runs in its own daemon thread so the server keeps accepting clients
    while the operator uses the menu.
    """
    predictor = TransferTimePredictor()
    if predictor.configured():
        print(f'[*] Analysis menu: LLM provider ready ({predictor.provider}, '
              f'model {predictor.model})')
    else:
        print('[*] Analysis menu: no LLM key found, predictions use the '
              'built-in bandwidth model')
    while True:
        print(MENU)
        try:
            choice = input('analysis> ').strip()
        except (EOFError, KeyboardInterrupt):
            print('\n[*] Analysis menu closed.')
            return
        if choice == '1':
            try:
                size = _ask('file size in bytes', 1048576, int)
                if size <= 0:
                    print('[!] file size must be positive')
                    continue
                protocol = _ask('protocol tcp/udp', 'tcp').lower()
                concurrency = _ask('concurrent transfers', 1, int)
                if concurrency < 1:
                    print('[!] concurrency must be at least 1')
                    continue
            except ValueError:
                print('[!] please enter whole numbers for size and concurrency')
                continue
            print(f'[*] Asking the LLM for {size} bytes over {protocol} '
                  f'with {concurrency} concurrent transfer(s)...')
            result = predictor.compare(size, protocol, concurrency)
            print(f'Transfer time for {size} bytes over {protocol}:')
            for line in format_comparison(result):
                print(line)
            if result['error']:
                print(f'  LLM error       : {result["error"]}')
        elif choice == '2':
            print_summary()
        elif choice == '0':
            print('[*] Shutting down server.')
            sys.stdout.flush()
            os._exit(0)
        else:
            print('[!] unknown choice; use 1, 2 or 0')


def main():
    # menu thread reads the console while the accept loop below keeps serving
    threading.Thread(target=analysis_menu, name='analysis-menu', daemon=True).start()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server_tcp:
        #lets you restart the server right away without an address in use error
        server_tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_tcp.bind((host, port))
        server_tcp.listen(6)
        print(f'[*] Server listening on {host}:{port}')
        #wait for client connections forever
        try:
            while True:
                #accept() pauses here until a client connects
                connection, addr = server_tcp.accept()
                # hand the client to a new thread, then go straight back to accept()
                thread = threading.Thread(target=handle_client, args=(connection, addr), daemon=True)
                thread.start()
        except KeyboardInterrupt:
            print('\n[*] Server stopped.')
 
 
if __name__ == '__main__':
    main()