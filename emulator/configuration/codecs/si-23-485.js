function decodeUplink(input) {
  var b = input.bytes;
  if (b.length < 8) return { errors: ["кадр Вега короче 8 байт"] };
  var d = { reason: b[0], setting: b[1], totalSize: b[2] | (b[3] << 8), chunkSize: b[4],
            packetIndex: b[5], packetCount: b[6], chunk: "" };
  if (d.reason !== 13) return { data: d, warnings: ["причина передачи " + d.reason + ", ожидалась 13"] };
  for (var i = 7; i < b.length; i++) d.chunk += ("0" + b[i].toString(16)).slice(-2);
  if (d.packetCount === 1 && d.chunkSize === d.totalSize && d.totalSize % 2 === 0) {
    d.words = [];
    for (var j = 7; j + 1 < b.length; j += 2) d.words.push((b[j] << 8) | b[j + 1]);
  }
  return { data: d };
}
