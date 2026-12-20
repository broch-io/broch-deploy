// Creates the Developer Access wildcard record, *.<access domain> A 127.200.0.1, in the Azure DNS zone
// that holds the Access names. main.bicep deploys it at the DNS zone's resource group when the
// deployment creates records itself (dnsAutoRecords=Auto) and the provider is Azure DNS.
// The record points at each developer's own machine, where the broch CLI listens, never at this VM,
// so Caddy's automatic records (which follow this VM's public IP) cannot make it. An Azure DNS
// record set is replaced by a second deployment with the same name, so a redeploy is safe.
// Copyright (c) 2026 Broch, LLC. All rights reserved.

@description('Name of the Azure DNS zone (in this resource group) that holds the Access domain.')
param zoneName string

@description('Record set name relative to the zone, for example *.access.')
param recordName string

@description('The loopback address Access names resolve to.')
param loopbackAddress string = '127.200.0.1'

resource zone 'Microsoft.Network/dnsZones@2018-05-01' existing = {
  name: zoneName
}

resource accessWildcard 'Microsoft.Network/dnsZones/A@2018-05-01' = {
  parent: zone
  name: recordName
  properties: {
    TTL: 300
    ARecords: [
      {
        ipv4Address: loopbackAddress
      }
    ]
  }
}
