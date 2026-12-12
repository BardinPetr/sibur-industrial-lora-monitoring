function decodeUplink(input) {
  var b = input.bytes;
  if (b.length < 1) return { errors: ["кадр Вега пуст"] };

  var reason = b[0];
  var setting, totalSize, chunkSize, packetIndex, packetCount, dataOffset;
  var d = { reason: reason };

  if (reason === 13) {
    if (b.length < 8) return { errors: ["кадр Вега короче заголовка"] };
    setting = b[1];
    totalSize = b[2] | (b[3] << 8);
    chunkSize = b[4];
    packetIndex = b[5];
    packetCount = b[6];
    dataOffset = 7;
  } else if (reason === 4) {
    if (b.length < 10) return { errors: ["кадр ModBus RTU короче заголовка"] };
    setting = b[1];
    totalSize = b[2] | (b[3] << 8);
    chunkSize = b[4];
    packetIndex = b[5];
    packetCount = b[6];
    d.startAddress = b[7] | (b[8] << 8);
    dataOffset = 9;
  } else if (reason === 5 || reason === 6) {
    if (reason === 5 && b.length < 12) {
      return { errors: ["кадр с меткой времени короче заголовка"] };
    }
    if (reason === 6 && b.length < 14) {
      return { errors: ["кадр ModBus RTU с меткой времени короче заголовка"] };
    }
    var timestamp = (b[1] | (b[2] << 8) | (b[3] << 16) | (b[4] << 24)) >>> 0;
    setting = b[5];
    totalSize = b[6] | (b[7] << 8);
    chunkSize = b[8];
    packetIndex = b[9];
    packetCount = b[10];
    d.timestamp = timestamp;
    if (reason === 6) {
      d.startAddress = b[11] | (b[12] << 8);
      dataOffset = 13;
    } else {
      dataOffset = 11;
    }
  } else {
    return { data: d, warnings: ["неподдерживаемая причина передачи пакета " + reason] };
  }

  d.setting = setting;
  d.totalSize = totalSize;
  d.chunkSize = chunkSize;
  d.packetIndex = packetIndex;
  d.packetCount = packetCount;
  if (b.length !== dataOffset + chunkSize) {
    return { errors: ["размер данных Вега не совпадает с chunkSize"] };
  }
  if (packetCount === 0 || packetIndex >= packetCount) {
    return { errors: ["некорректный номер или количество пакетов Вега"] };
  }

  d.chunk = "";
  for (var i = dataOffset; i < b.length; i++) {
    d.chunk += ("0" + b[i].toString(16)).slice(-2);
  }

  if (reason === 13 && packetCount === 1 && chunkSize === totalSize && totalSize % 2 === 0) {
    d.words = [];
    for (var j = dataOffset; j + 1 < b.length; j += 2) {
      d.words.push((b[j] << 8) | b[j + 1]);
    }
  }
  return { data: d };
}
