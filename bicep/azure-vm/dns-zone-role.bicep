// Grants a principal the "DNS Zone Contributor" role on ONE DNS zone in this resource group.
// main.bicep uses it for dnsSubzone=Create: the zone is the Broch host itself, so Caddy's DNS-01
// challenge and the A records both land in it, and the VM's managed identity needs no rights on
// any other zone (dns-role.bicep is the resource-group-scoped grant for a zone the template did
// not create). A module, not a resource in main.bicep, so the assignment's name can include the
// principal: a recreated VM gets a new system-assigned identity, and an assignment of the same
// name for a different principal is refused (RoleAssignmentUpdateNotPermitted).
// Copyright (c) 2026 Broch, LLC. All rights reserved.

@description('Name of the DNS zone (in this resource group) to grant on.')
param zoneName string

@description('Principal (the VM managed identity) to grant DNS Zone Contributor.')
param principalId string

@description('DNS Zone Contributor role definition ID.')
param roleDefinitionId string = 'befefa01-2a29-4197-83a8-272ff33ce314'

resource zone 'Microsoft.Network/dnsZones@2018-05-01' existing = {
  name: zoneName
}

resource dnsZoneContributor 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(zone.id, principalId, roleDefinitionId)
  scope: zone
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitionId)
  }
}
