import socket,socketserver,selectors
class Relay(socketserver.BaseRequestHandler):
 def handle(self):
  with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as target:
   target.connect('/proxy/proxy.sock')
   with selectors.DefaultSelector() as poll:
    poll.register(self.request,selectors.EVENT_READ,target);poll.register(target,selectors.EVENT_READ,self.request)
    while True:
     events=poll.select(timeout=20)
     if not events:return
     for key,_ in events:
      chunk=key.fileobj.recv(65536)
      if not chunk:return
      key.data.sendall(chunk)
class Server(socketserver.ThreadingTCPServer):allow_reuse_address=True;daemon_threads=True
Server(('0.0.0.0',8080),Relay).serve_forever()
